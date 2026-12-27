"""Readable sentence of a log row, composed when it is read (messages.py, api.py)."""

from datetime import timedelta
from io import StringIO
from types import SimpleNamespace

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.db.models.signals import post_delete, post_save, pre_save
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone, translation
from django.utils.functional import lazy
from rest_framework.test import APIClient

from fmc_django.auth import log_messages
from fmc_django.system.log import (
    REJECTION_MESSAGES,
    LogCode,
    LogMessages,
    log_event,
    log_m2m,
    reserved,
)
from fmc_django.system.log import messages as messages_module
from fmc_django.system.log.messages import clean_params, describe_row, is_personal_model
from fmc_django.system.log.models import Log
from fmc_django.system.log.redaction import REDACTED
from fmc_django.system.log.writing import track_model
from tests.models import Document, Folder, Person, Tag

URL = "/api/manage/system/logs/"
LOGIN_FAILED = LogCode("TST", "AU", 4, "W", message=log_messages.LOGIN_FAILED)


def both(it, en):
    """A lazy text that follows the active language, like a translated message."""
    return lazy(lambda: it if translation.get_language().startswith("it") else en, str)()


DOCUMENT_MESSAGES = LogMessages(
    created=both("Creato il documento %(name)s", "Created the document %(name)s"),
    updated=both("Modificato il documento %(name)s: %(fields)s", "Edited the document %(name)s: %(fields)s"),
    deleted=both("Eliminato il documento %(name)s", "Deleted the document %(name)s"),
)
FOLDER_MESSAGES = LogMessages(
    created=both("Creata la cartella %(name)s", "Created the folder %(name)s"),
    updated=both("Modificata la cartella %(name)s: %(fields)s", "Edited the folder %(name)s: %(fields)s"),
    deleted=both("Eliminata la cartella %(name)s", "Deleted the folder %(name)s"),
)
PERSON_MESSAGES = LogMessages(
    created=both("Creata la persona %(name)s", "Created the person %(name)s"),
    updated=both("Modificata la persona %(name)s: %(fields)s", "Edited the person %(name)s: %(fields)s"),
    deleted=both("Eliminata la persona %(name)s", "Deleted the person %(name)s"),
)


def track(testcase, model, messages=None):
    """track_model() for one test: the signals and the sentences go away at the end."""
    track_model("TST", model, messages=messages)
    label = model._meta.label

    def undo():
        for signal, name in ((pre_save, "pre_save"), (post_save, "post_save"), (post_delete, "post_delete")):
            signal.disconnect(sender=model, dispatch_uid=f"fmc_log.{label}.{name}")
        messages_module._registry.pop(label, None)

    testcase.addCleanup(undo)


def sentence(log, language="en"):
    with translation.override(language):
        return describe_row(log)


@override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
class SentenceTestCase(TestCase):
    def last(self):
        return Log.objects.latest("pk")


class RecordSentenceTests(SentenceTestCase):
    def setUp(self):
        track(self, Document, DOCUMENT_MESSAGES)
        track(self, Folder, FOLDER_MESSAGES)

    def test_create_update_delete(self):
        document = Document.objects.create(title="Quarterly report")
        self.assertEqual(sentence(self.last()), "Created the document «Quarterly report»")
        document.title, document.status = "Annual report", "sent"
        document.save()
        self.assertEqual(sentence(self.last()), "Edited the document «Annual report»: title, status")
        pk = document.pk
        document.delete()
        self.assertEqual(sentence(self.last()), f"Deleted the document «Annual report» (#{pk})")

    def test_gender_and_language(self):
        Document.objects.create(title="Verbale")
        Folder.objects.create(name="Archivio")
        folder_row = self.last()
        document_row = Log.objects.filter(entity="tests.Document").get()
        self.assertEqual(sentence(document_row, "it"), "Creato il documento «Verbale»")
        self.assertEqual(sentence(folder_row, "it"), "Creata la cartella «Archivio»")
        self.assertEqual(sentence(folder_row, "en"), "Created the folder «Archivio»")

    def test_fields_use_the_current_label_not_the_saved_one(self):
        document = Document.objects.create(title="A")
        document.title = "B"
        document.save()
        row = self.last()
        row.detail["changes"][0]["label"] = "Old label in another language"
        self.assertEqual(sentence(row), "Edited the document «B»: title")

    def test_field_unknown_to_the_model_uses_the_saved_label(self):
        document = Document.objects.create(title="A")
        row = Log.objects.create(
            domain="TST",
            object_code="DC",
            code="TSTDC02I",
            severity="I",
            entity="tests.Document",
            object_id=str(document.pk),
            action="update",
            summary="UPDATE | 'A' | Document",
            detail={"info": "A", "changes": [{"field": "removed_field", "label": "Old field", "old": 1, "new": 2}]},
        )
        self.assertEqual(sentence(row), "Edited the document «A»: old field")

    def test_labels_start_lowercase_but_acronyms_stay(self):
        labels = ["Titolo", "Descrizione", "P.IVA", "PEC", "IBAN", "SDI code", "Codice SDI", "X"]
        changes = [{"field": f"gone{i}", "label": label, "old": 1, "new": 2} for i, label in enumerate(labels)]
        row = Log.objects.create(
            domain="TST",
            object_code="DC",
            code="TSTDC02I",
            severity="I",
            entity="tests.Document",
            object_id="1",
            action="update",
            summary="UPDATE | 'A' | Document",
            detail={"info": "A", "changes": changes},
        )
        for language in ("it", "en"):
            self.assertEqual(
                sentence(row, language),
                "Edited the document «A»: titolo, descrizione, P.IVA, PEC, IBAN, SDI code, codice SDI, X"
                if language == "en"
                else "Modificato il documento «A»: titolo, descrizione, P.IVA, PEC, IBAN, SDI code, codice SDI, X",
            )
        # summary e changes salvati restano com'erano.
        self.assertEqual(row.detail["changes"][0]["label"], "Titolo")

    def test_update_without_fields_has_no_dangling_colon(self):
        document = Document.objects.create(title="A")
        row = Log.objects.create(
            domain="TST",
            object_code="DC",
            code="TSTDC02I",
            severity="I",
            entity="tests.Document",
            object_id=str(document.pk),
            action="update",
            summary="UPDATE | 'A' | Document",
            detail={"info": "A", "changes": None},
        )
        self.assertEqual(sentence(row), "Edited the document «A»")

    def test_many_to_many_row(self):
        document = Document.objects.create(title="A")
        tag = Tag.objects.create(name="t")
        log_m2m("TST", document, "m2m_add", "tags", "Tags", [tag.pk])
        self.assertEqual(sentence(self.last()), "Edited the document «A»: tags")

    def test_long_names_are_cut_and_many_fields_listed_with_ellipsis(self):
        document = Document.objects.create(title="x" * 100)  # il massimo del campo: PostgreSQL lo controlla
        self.assertLessEqual(len(sentence(self.last())), len("Created the document «»") + 80)
        changes = [{"field": f"f{i}", "label": f"Field {i}", "old": 1, "new": 2} for i in range(15)]
        row = Log.objects.create(
            domain="TST",
            object_code="DC",
            code="TSTDC02I",
            severity="I",
            entity="tests.Document",
            object_id=str(document.pk),
            action="update",
            summary="UPDATE",
            detail={"info": "A", "changes": changes},
        )
        self.assertTrue(sentence(row).endswith("field 9, …"))


class PersonalRecordTests(SentenceTestCase):
    def setUp(self):
        track(self, Person, PERSON_MESSAGES)

    def test_personal_model_is_named_by_id_never_by_name(self):
        person = Person.objects.create(name="Mario Rossi", email="mario@example.com")
        self.assertEqual(sentence(self.last()), f"Created the person #{person.pk}")
        person.name, person.email = "Luigi Verdi", "luigi@example.com"
        person.save()
        row = self.last()
        self.assertEqual(sentence(row), f"Edited the person #{person.pk}: name, email")
        pk = person.pk
        person.delete()
        for text in (sentence(self.last()), sentence(self.last(), "it")):
            for secret in ("Mario", "Rossi", "Luigi", "Verdi", "example.com"):
                self.assertNotIn(secret, text)
        self.assertEqual(sentence(self.last(), "it"), f"Eliminata la persona #{pk}")

    def test_personal_model_without_sentences_uses_the_generic_form_with_id(self):
        messages_module._registry.pop("tests.Person", None)
        person = Person.objects.create(name="Mario Rossi")
        self.assertEqual(sentence(self.last()), f"Creation · person #{person.pk}")

    def test_personal_flag_is_read_from_the_model(self):
        self.assertTrue(is_personal_model(Person))
        self.assertFalse(is_personal_model(Document))
        self.assertTrue(is_personal_model(SimpleNamespace(gdpr_str_is_personal=True)))

    def test_missing_model_with_a_personal_looking_info_uses_the_id(self):
        row = Log.objects.create(
            domain="TST",
            object_code="DB",
            code="TSTDB03I",
            severity="I",
            entity="old_app.Customer",
            object_id="9",
            action="delete",
            summary="DELETE | 'Customer #9' | Customer",
            detail={"info": "Customer #9", "data": {"name": "[REDACTED]"}},
        )
        self.assertEqual(sentence(row), "Deletion · old_app.Customer #9")


class SensitiveFieldsTests(SentenceTestCase):
    def test_only_labels_of_secret_fields_never_values(self):
        track(self, Document, DOCUMENT_MESSAGES)
        document = Document.objects.create(title="A")
        document.api_key, document.token, document.private_notes = "KEY-VALUE-1", "TOKEN-VALUE-2", "NOTES-VALUE-3"
        document.save()
        text = sentence(self.last())
        self.assertEqual(text, "Edited the document «A»: api key, token, private notes")
        for value in ("KEY-VALUE-1", "TOKEN-VALUE-2", "NOTES-VALUE-3", REDACTED):
            self.assertNotIn(value, text)


class GenericFormTests(SentenceTestCase):
    def test_without_messages(self):
        track(self, Folder)
        folder = Folder.objects.create(name="Archive")
        self.assertEqual(sentence(self.last()), "Creation · folder «Archive»")
        self.assertEqual(sentence(self.last(), "it"), "Creazione · folder «Archive»")
        folder.name = "Old archive"
        folder.save()
        self.assertEqual(sentence(self.last(), "it"), "Modifica · folder «Old archive» · name")
        pk = folder.pk
        folder.delete()
        self.assertEqual(sentence(self.last(), "it"), f"Eliminazione · folder «Old archive» (#{pk})")

    def test_model_that_no_longer_exists(self):
        row = Log.objects.create(
            domain="TST",
            object_code="DB",
            code="TSTDB02I",
            severity="I",
            entity="gone.Thing",
            object_id="4",
            action="update",
            summary="UPDATE | 'Box' | Thing\nsize: 1 → 2",
            detail={"info": "Box", "changes": [{"field": "size", "label": "Size", "old": 1, "new": 2}]},
        )
        # Senza il modello il nome potrebbe essere di una persona: solo `<tabella> #id`.
        self.assertEqual(sentence(row), "Edit · gone.Thing #4 · size")
        self.assertNotIn("Box", sentence(row))

    def test_old_row_gets_the_sentence_of_the_registered_model(self):
        # Una riga scritta prima delle frasi (nessuna chiave nuova nel dettaglio) ha la frase di oggi.
        folder = Folder.objects.create(name="Before")
        old = Log.objects.create(
            domain="TST",
            object_code="DB",
            code="TSTDB01I",
            severity="I",
            entity="tests.Folder",
            object_id=str(folder.pk),
            action="create",
            summary="CREATE | 'Before' | Folder",
            detail={"action": "create", "info": "Before", "changes": None, "data": None},
        )
        track(self, Folder, FOLDER_MESSAGES)
        self.assertEqual(sentence(old, "it"), "Creata la cartella «Before»")


@override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
class OwnCodeTests(TestCase):
    def test_sentence_with_params_in_both_languages(self):
        entity = get_user_model()._meta.label
        log_event(LOGIN_FAILED, "login_failed", entity=entity, object_id=7, params={"ip": "93.40.12.8"})
        row = Log.objects.get()
        self.assertEqual(sentence(row, "it"), "Accesso non riuscito per l'utente #7 da 93.40.12.8")
        self.assertEqual(sentence(row, "en"), "Login failed for user #7 from 93.40.12.8")
        self.assertEqual(row.detail["params"], {"ip": "93.40.12.8"})
        self.assertEqual(row.detail["message"], "Login failed for user %(record)s from %(ip)s")

    def test_every_account_sentence_names_the_user_of_the_row(self):
        # L31: the name when the page read it, `#id` without one; both languages have the placeholder.
        user = get_user_model().objects.create_user("anna", password="x-long-password-1")
        texts = {name: text for name, text in vars(log_messages).items() if name.isupper()}
        self.assertGreater(len(texts), 10)
        for number, (constant, text) in enumerate(sorted(texts.items()), start=4):
            if constant == "LOGIN_FAILED_UNKNOWN_USER":
                continue
            code = LogCode("TST", "AU", number, "I", message=text)
            log_event(code, "login", instance=user, params={"ip": "1.2.3.4", "method": "app", "removed": 2})
            row = Log.objects.get(code=code.code)
            for language in ("it", "en"):
                with self.subTest(text=constant, language=language), translation.override(language):
                    self.assertIn("«anna»", describe_row(row, name="anna"))
                    self.assertIn(f"#{user.pk}", describe_row(row, name=None))

    def test_a_row_written_with_the_sentences_of_before_is_still_translated(self):
        old = "Backup codes renewed for user #%(user)s"
        log_event(LogCode("TST", "AU", 4, "I", message=old), "login", params={"user": 7})
        self.assertEqual(sentence(Log.objects.get(), "it"), "Codici di riserva rinnovati per l'utente #7")

    def test_summary_and_search_do_not_change(self):
        plain = LogCode("TST", "AU", 4, "W")
        log_event(plain, "login_failed", info="Login failed")
        log_event(LOGIN_FAILED, "login_failed", info="Login failed", params={"user": 7, "ip": "1.2.3.4"})
        first, second = Log.objects.order_by("pk")
        self.assertEqual(first.summary, second.summary)
        self.assertNotIn("message", first.detail)
        self.assertNotIn("params", first.detail)

    def test_two_factor_texts_of_the_package(self):
        code = LogCode("TST", "AU", 5, "W", message=log_messages.MFA_FAILED)
        entity = get_user_model()._meta.label
        log_event(code, "login_failed", entity=entity, object_id=7, params={"method": "app"})
        self.assertEqual(sentence(Log.objects.get(), "it"), "Codice della doppia chiave errato (app) per l'utente #7")

    def test_rejection_message_of_the_package(self):
        log_event(
            reserved("TST", "AU", 93, REJECTION_MESSAGES[93]), "rejected", params={"method": "GET", "status": 403}
        )
        self.assertEqual(sentence(Log.objects.get(), "it"), "Accesso negato (GET, 403)")

    def test_row_without_message_falls_back_to_info_then_summary(self):
        log_event(LogCode("TST", "ML", 4, "I"), "bulk", info="Sent 3 emails")
        self.assertEqual(sentence(Log.objects.get()), "Sent 3 emails")
        row = Log.objects.create(
            domain="TST",
            object_code="ML",
            code="TSTML04I",
            severity="I",
            action="bulk",
            summary="BULK | x\nline 2",
            detail={},
        )
        self.assertEqual(sentence(row), "BULK | x")

    def test_params_never_carry_personal_data_or_secrets(self):
        code = LogCode("TST", "AU", 6, "W", message="%(user)s %(password)s %(contact)s")
        log_event(code, "login_failed", params={"user": 3, "password": "hunter2", "contact": "mario@example.com"})
        row = Log.objects.get()
        self.assertEqual(row.detail["params"], {"user": 3, "password": REDACTED, "contact": REDACTED})
        text = sentence(row)
        self.assertEqual(text, f"3 {REDACTED} {REDACTED}")
        self.assertNotIn("hunter2", str(row.detail))
        self.assertNotIn("mario", str(row.detail))

    def test_params_accept_only_simple_values(self):
        simple = {"a": 1, "b": 1.5, "c": True, "d": None, "e": "x"}
        self.assertEqual(clean_params(simple), simple)
        for value in (Document(), [1], {"a": 1}, object(), float("nan"), b"x"):
            with self.subTest(value=value), self.assertRaises((TypeError, ValueError)):
                clean_params({"value": value})
        with self.assertRaises(ValueError):
            clean_params({"not an identifier": 1})
        with self.assertRaises(TypeError):
            clean_params([("a", 1)])
        self.assertLessEqual(len(clean_params({"text": "x" * 1000})["text"]), 200)

    def test_log_event_rejects_a_model_as_param(self):
        with self.assertRaises(TypeError):
            log_event(LOGIN_FAILED, "login_failed", params={"user": get_user_model()(pk=1)})
        self.assertFalse(Log.objects.exists())

    def test_wrong_placeholders_fall_back_to_info(self):
        code = LogCode("TST", "AU", 7, "W", message="Hello %(missing)s")
        log_event(code, "login_failed", info="Fallback info", params={"user": 1})
        self.assertEqual(sentence(Log.objects.get()), "Fallback info")

    def test_logcode_stays_compatible(self):
        code = LogCode("TST", "ML", 4, "I")
        self.assertEqual(code.message, "")
        self.assertEqual(LogCode.parse("TSTML04I"), code)
        self.assertEqual(str(LogCode("TST", "ML", 4, "I", message="x")), "TSTML04I")


@override_settings(FMC_LOG_DOMAINS={"SYS": "system"})
class CommandSentenceTests(TestCase):
    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_cleanup_summary_row_has_a_sentence(self):
        call_command("cleanup_old_logs", stdout=StringIO())
        row = Log.objects.get(code="SYSLG10I")
        self.assertEqual(row.detail["params"], {"info": 0, "warnings_and_errors": 0})
        self.assertEqual(sentence(row, "it"), "Righe del log scadute eliminate: 0 informazioni, 0 avvisi ed errori")
        self.assertEqual(sentence(row), "Old log rows deleted: 0 information, 0 warnings and errors")

    @override_settings(FMC_LOG_CLEANUP_CODE="SYSLG10I")
    def test_cleanup_sentence_names_the_system_rows_deleted(self):
        old = Log.objects.create(
            domain="SYS", object_code="LG", code="SYSLG10I", severity="I", action="bulk", summary="x"
        )
        Log.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=2190))
        call_command("cleanup_old_logs", stdout=StringIO())
        row = Log.objects.get(code="SYSLG10I")
        self.assertEqual(
            sentence(row, "it"),
            "Righe del log scadute eliminate: 0 informazioni, 0 avvisi ed errori, 1 righe di sistema",
        )
        self.assertEqual(sentence(row), "Old log rows deleted: 0 information, 0 warnings and errors, 1 system rows")

    @override_settings(FMC_SETTINGS_ROTATE_CODE="SYSIS11I", SETTINGS_ENCRYPTION_KEY=Fernet.generate_key().decode())
    def test_rotation_summary_row_has_a_sentence(self):
        call_command("rotate_encryption_key", stdout=StringIO())
        row = Log.objects.get(code="SYSIS11I")
        self.assertEqual(sentence(row, "it"), "Chiave di cifratura ruotata: 0 segreti cifrati di nuovo, 0 illeggibili")


def make_row(**fields):
    values = {
        "domain": "CMP",
        "object_code": "DC",
        "code": "CMPDC02I",
        "severity": "I",
        "entity": "tests.Document",
        "object_id": "1",
        "action": "update",
        "summary": "UPDATE | 'Box' | Document",
        "detail": {"info": "Box"},
        **fields,
    }
    return Log.objects.create(**values)


class CopiedRowTests(SentenceTestCase):
    def setUp(self):
        track(self, Document, DOCUMENT_MESSAGES)

    def test_kind_comes_from_the_action_not_from_the_number(self):
        # Righe copiate da altre tabelle: CMP0002W è una cancellazione, CMP0003I una creazione.
        deleted = make_row(object_code="DB", code="CMPDB02W", severity="W", action="delete")
        created = make_row(object_code="DB", code="CMPDB03I", action="create")
        updated = make_row(object_code="DB", code="CMPDB01I", action="m2m_add")
        self.assertEqual(sentence(deleted), "Deleted the document «Box» (#1)")
        self.assertEqual(sentence(created), "Created the document «Box»")
        self.assertEqual(sentence(updated), "Edited the document «Box»")

    def test_unknown_or_missing_action_falls_back(self):
        for action in ("login", "bulk", ""):
            with self.subTest(action=action):
                self.assertEqual(sentence(make_row(object_code="DB", code="CMPDB03I", action=action)), "Box")


class SafeFormatTests(TestCase):
    def row(self, template, params):
        return make_row(
            code="CMPML04I",
            object_code="ML",
            entity="",
            action="bulk",
            detail={"info": "Fallback", "message": template, "params": params},
        )

    def test_only_simple_placeholders(self):
        for template in ("%(a)999999999s", "%(a)5s", "%(a).2s", "%(a)*d", "%s", "%d", "100% sure", "%(a)f"):
            with self.subTest(template=template):
                self.assertEqual(sentence(self.row(template, {"a": "x"})), "Fallback")
        self.assertEqual(sentence(self.row("%(a)d done, 100%%", {"a": 5})), "5 done, 100%")
        self.assertEqual(sentence(self.row("%(a)d", {"a": "text"})), "Fallback")

    def test_values_and_sentence_are_cut_when_read(self):
        self.assertEqual(len(sentence(self.row("%(a)s", {"a": "x" * 5000}))), 200)
        long_template = "%(a)s " * 400
        self.assertEqual(sentence(self.row(long_template, {"a": "x"})), "Fallback")


class PersonalFallbackTests(TestCase):
    def test_personal_model_never_shows_info_or_summary(self):
        row = make_row(
            entity="tests.Person",
            object_id="8",
            action="bulk",
            summary="BULK | 'Mario Rossi' | Person",
            detail={"info": "Mario Rossi mario@example.com"},
        )
        self.assertEqual(sentence(row), "person #8 · bulk")
        row = make_row(
            entity="tests.Person",
            object_id="8",
            action="update",
            detail={"info": "Mario Rossi", "changes": [{"field": "name", "label": "Name", "old": 1, "new": 2}]},
        )
        text = sentence(row)
        self.assertEqual(text, "Edit · person #8 · name")
        self.assertNotIn("Mario", text)


class UnknownActionTests(TestCase):
    def test_personal_model_keeps_the_action_to_stay_distinguishable(self):
        for action in ("update_noop", "legacy", "email_sent"):
            row = make_row(
                entity="tests.Person",
                object_id="12",
                action=action,
                summary="x | 'Mario Rossi'",
                detail={"info": "Mario Rossi"},
            )
            with self.subTest(action=action):
                self.assertEqual(sentence(row), f"person #12 · {action}")

    def test_missing_model_never_shows_a_name(self):
        row = make_row(entity="old_app.Customer", object_id="9", action="legacy", detail={"info": "Mario Rossi"})
        self.assertEqual(sentence(row), "old_app.Customer #9 · legacy")
        row = make_row(entity="old_app.Customer", object_id="9", action="legacy", detail={"info": "Customer #9"})
        self.assertEqual(sentence(row), "Customer #9 · legacy")

    def test_empty_object_id_leaves_no_trailing_space(self):
        row = make_row(entity="old_app.Customer", object_id="", action="email_sent", detail={"info": "Mario"})
        self.assertEqual(sentence(row), "old_app.Customer · email_sent")
        row = make_row(entity="old_app.Customer", object_id="", action="delete", detail={"info": "Mario"})
        self.assertEqual(sentence(row), "Deletion · old_app.Customer")
        row = make_row(entity="tests.Person", object_id="", action="email_sent", detail={})
        self.assertEqual(sentence(row), "person · email_sent")

    def test_row_without_action_and_personal_model(self):
        row = make_row(entity="tests.Person", object_id="3", action="", detail={"info": "Mario Rossi"})
        self.assertEqual(sentence(row), "person #3")

    def test_params_that_are_not_simple_are_dropped_when_read(self):
        def row(template):
            return make_row(
                code="CMPML04I",
                object_code="ML",
                entity="",
                action="bulk",
                detail={"info": "Fallback", "message": template, "params": {"a": [1, 2], "b": "ok", "c": {"x": 1}}},
            )

        self.assertEqual(sentence(row("%(b)s")), "ok")
        self.assertEqual(sentence(row("%(a)s")), "Fallback")
        self.assertEqual(sentence(row("%(c)s")), "Fallback")


class MalformedRowTests(TestCase):
    def test_malformed_rows_do_not_fail(self):
        details = [
            "a text",
            [1, 2],
            {},
            {"info": 5, "changes": 7},
            {"changes": [1, "x", None, {"field": 3}], "info": "ok"},
            {"message": 5},
            {"message": "Hello %(name)s", "params": "no"},
            {"message": "Hello %s %s", "params": {"a": 1}},
        ]
        for code in ("TSTDC02I", "BAD", "", "TSTDB99E"):
            for detail in details:
                Log.objects.create(
                    domain="TST",
                    object_code="DC",
                    code=code,
                    severity="I",
                    entity="tests.Document",
                    object_id="1",
                    action="update",
                    summary="UPDATE | x",
                    detail=detail,
                )
        staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        api = APIClient()
        api.force_authenticate(staff)
        response = api.get(URL, {"page_size": 100})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()["results"]), 10)
        for row in Log.objects.all():
            self.assertIsInstance(describe_row(row), str)


class ApiTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user("staff", password="x-long-password", is_staff=True)
        self.api = APIClient()
        self.api.force_authenticate(self.staff)
        track(self, Document, DOCUMENT_MESSAGES)

    def rows(self, language="en"):
        with translation.override(language):
            response = self.api.get(URL)
        self.assertEqual(response.status_code, 200)
        return response.json()["results"]

    @override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
    def test_message_field_in_the_language_of_the_request(self):
        Document.objects.create(title="Verbale")
        self.assertEqual(self.rows("it")[0]["message"], "Creato il documento «Verbale»")
        self.assertEqual(self.rows("en")[0]["message"], "Created the document «Verbale»")

    @override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
    def test_summary_and_detail_unchanged(self):
        document = Document.objects.create(title="Verbale")
        saved = Log.objects.get().detail
        row = self.rows()[0]
        self.assertEqual(row["summary"], Log.objects.get().summary)
        self.assertTrue(row["summary"].startswith("CREATE | 'Verbale' | Document"))
        self.assertEqual(
            row["detail"],
            {
                "action": "create",
                "info": "Verbale",
                "changes": None,
                "data": None,
                "data_display": {},
                "data_labels": {},
                "reasons": None,
            },
        )
        # The API shapes the detail when it reads it: the saved row stays as it was.
        self.assertEqual(Log.objects.get().detail, saved)
        self.assertNotIn("message", saved)
        self.assertEqual(row["object_id"], str(document.pk))

    @override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
    def test_search_still_uses_the_summary(self):
        Document.objects.create(title="Verbale")
        response = self.api.get(URL, {"search": "verbale"})
        self.assertEqual(len(response.json()["results"]), 1)
        self.assertEqual(len(self.api.get(URL, {"search": "Creato il documento"}).json()["results"]), 0)

    @override_settings(FMC_LOG_DOMAINS={"TST": "tests"})
    def test_number_of_queries_does_not_depend_on_the_rows(self):
        folder = Folder.objects.create(name="F")
        Document.objects.create(title="One", folder=folder)

        def count():
            with CaptureQueriesContext(connection) as queries:
                self.rows()
            return len(queries)

        few = count()
        for number in range(8):
            document = Document.objects.create(title=f"Doc {number}", folder=folder)
            document.title = "changed"
            document.save()
            log_event(LOGIN_FAILED, "login_failed", params={"user": number, "ip": "1.1.1.1"})
        self.assertEqual(count(), few)
