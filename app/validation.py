"""Small validation rules shared by HTML forms and JSON controllers."""

import re


def valid_email(value):
    return len(value) <= 120 and re.fullmatch(r"[^\s@]+@[^\s@]+", value) is not None
