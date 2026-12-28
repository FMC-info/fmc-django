"""Outgoing system emails (D14): a table of recipes, a first attempt after the commit and a command that retries.

App `fmc_django.system.mail`, label `fmc_mail`. A project registers each kind of email once and enqueues it.
"""

from .delivery import enqueue
from .registry import SkipEmail, register_email
from .signals import email_delivery_failed

__all__ = ["SkipEmail", "email_delivery_failed", "enqueue", "register_email"]
