# -*- coding: utf-8 -*-
"""Exceptions.  Every SparkError is reported to the user as one clear
"spark: ..." message (plus an optional hint) instead of a traceback."""
from __future__ import absolute_import, division, print_function, unicode_literals


class SparkError(Exception):
    exit_code = 1

    def __init__(self, message, hint=None):
        Exception.__init__(self, message)
        self.message = message
        self.hint = hint

    def __str__(self):
        return self.message


class ConfigError(SparkError):
    """runjob.cfg (or a defaults file) cannot be used."""


class LegacyStop(ConfigError):
    """runjob v2.08 would print `message` and stop (message is verbatim)."""


class LegacyCrash(ConfigError):
    """runjob v2.08 would abort with a Fortran runtime error."""


class LegacyUndefined(ConfigError):
    """runjob v2.08 would use an uninitialized variable (undefined result)."""


class RegistryError(SparkError):
    """versions.ini is missing or invalid, or a version key is unknown."""


class ClusterError(SparkError):
    """A node is unreachable or returned something unexpected."""


class PreflightError(SparkError):
    """The run directory or command is not fit to launch."""
