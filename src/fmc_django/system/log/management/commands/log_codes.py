"""Prints the vocabulary and the codes of the audit log (L26).

Sections: domains, objects (common areas and tables, sorted by code, a table with its label), severities,
the reserved codes (the same for every domain and object, written with `*` in place of the two: `*01I` is
also a valid filter in the log page) and the codes of the project, sorted by code, with the name of the
constant and the English sentence.

The codes of the project are the LogCode constants of the module `FMC_LOG_CODES_MODULE` (default
`common.log_codes`). The command prints on stdout only and writes no file; it does not check the
codes (`registry_errors()` in a test does).
Usage: python manage.py log_codes
"""

from importlib import import_module

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from fmc_django.common.settings import fmc_setting
from fmc_django.system.log.codes import RESERVED, SEVERITIES, LogCode, domains, objects, subsystems
from fmc_django.system.log.messages import source_text


class Command(BaseCommand):
    help = "Print the domains, objects, severities, reserved codes and the codes of the project."

    def handle(self, *args, **options):
        # Prima il modulo: se manca per davvero l'errore esce senza aver stampato metà elenco.
        module = self._load_module()
        known_domains = domains()
        self._section("Domains", {key: known_domains[key] for key in sorted(known_domains)}, "FMC_LOG_DOMAINS")
        # Tutte le voci, anche due con la stessa sigla: il comando stampa, i controlli stanno altrove.
        tables = [(str(code), label) for label, code in objects().items()]
        self._heading("Objects")
        areas = [(code, source_text(text)) for code, text in subsystems().items()]
        for code, description in sorted([*areas, *tables], key=lambda row: (row[0], str(row[1]))):
            self.stdout.write(f"  {code}  {description}")
        self._section("Severities", SEVERITIES)
        self._heading("Reserved codes (the same for every domain and object: * stands for them)")
        for number, (severity, operation) in sorted(RESERVED.items()):
            self.stdout.write(f"  *{number:02d}{severity}  {operation}")
        self._heading("Codes of the project")
        if module is None:
            path = fmc_setting("FMC_LOG_CODES_MODULE")
            self.stdout.write(self.style.WARNING(f"  Warning: the module {path!r} does not exist."))
            return
        rows = sorted(
            ((value.code, name, value) for name, value in vars(module).items() if isinstance(value, LogCode)),
            key=lambda row: (row[0], row[1]),
        )
        if not rows:
            self.stdout.write(f"  (no LogCode in {module.__name__})")
        for code, name, value in rows:
            severity = f"{value.severity} {SEVERITIES.get(value.severity, '?')}"
            sentence = source_text(value.message) if value.message else "-"
            self.stdout.write(f"  {code}  {severity:<13}  {name}  {sentence}")

    def _heading(self, title):
        self.stdout.write("")
        self.stdout.write(self.style.MIGRATE_HEADING(title))

    def _section(self, title, items, setting=None):
        self._heading(title)
        if not items:
            self.stdout.write(f"  (none declared in {setting})" if setting else "  (none)")
        for key, description in items.items():
            self.stdout.write(f"  {key}  {description}")

    def _load_module(self):
        path = fmc_setting("FMC_LOG_CODES_MODULE")
        if not isinstance(path, str) or not path:
            raise CommandError("FMC_LOG_CODES_MODULE must be the dotted path of a module.")
        try:
            return import_module(path)
        except ModuleNotFoundError as exc:
            # Solo se manca proprio il modulo (o un suo pacchetto): un import che fallisce DENTRO
            # il modulo è un errore vero e si lascia salire.
            if exc.name is None or not (path == exc.name or path.startswith(f"{exc.name}.")):
                raise
            if hasattr(settings, "FMC_LOG_CODES_MODULE"):
                raise CommandError(f"FMC_LOG_CODES_MODULE is set to {path!r}, which cannot be imported.") from exc
            return None
