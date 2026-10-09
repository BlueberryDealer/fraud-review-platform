"""Amazon Cognito pre sign-up trigger: only SIT email addresses may register.

Attached to the fraud-review user pool's pre sign-up trigger. Cognito calls it
before creating any account; raising an exception refuses the sign-up, and
Cognito shows the message to the person signing up. The function only checks
the address. Cognito still emails a one-time code to prove the person controls
it, so a refused domain never receives anything.

Allowed domains come from the ALLOWED_EMAIL_DOMAINS environment variable,
comma-separated. Domains are matched exactly, so a look-alike such as
sit.singaporetech.edu.sg.example.com is refused.
"""

import os
import re

DEFAULT_DOMAINS = "sit.singaporetech.edu.sg,singaporetech.edu.sg"
LOCAL_PART = re.compile(r"^[A-Za-z0-9._%+-]{1,64}$")


def allowed_domains():
    raw = os.environ.get("ALLOWED_EMAIL_DOMAINS", DEFAULT_DOMAINS)
    return {domain.strip().lower() for domain in raw.split(",") if domain.strip()}


def is_allowed(email):
    if not isinstance(email, str) or not email.isascii():
        return False
    local, separator, domain = email.strip().lower().rpartition("@")
    return bool(separator) and LOCAL_PART.match(local) is not None and domain in allowed_domains()


def lambda_handler(event, context):
    email = event.get("request", {}).get("userAttributes", {}).get("email")
    if not is_allowed(email):
        raise ValueError("Sign-up is limited to SIT email addresses "
                         "(@sit.singaporetech.edu.sg or @singaporetech.edu.sg).")
    # Never auto-confirm or auto-verify: Cognito must still send its one-time code.
    return event
