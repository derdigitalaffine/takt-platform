"""Explicit, user-initiated specialist email. No automatic retries or external copies."""
import re
import smtplib
from . import notify, profiles

EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}",re.ASCII)


def valid_address(value):
    return bool(value and len(value)<=254 and EMAIL.fullmatch(value))


def reply_choices(user):
    """Only addresses from the sender's own account/profile. Never choose by default."""
    choices = []
    seen = set()
    for label, address in (("Konto-E-Mail",user.email),("Zusätzliche Kontakt-E-Mail",profiles.read(user).get("contact_email"))):
        address = str(address or "").strip()
        if valid_address(address) and address.casefold() not in seen:
            choices.append((address,label))
            seen.add(address.casefold())
    return choices


def clean(raw,user):
    to = str(raw.get("recipient") or "").strip()
    subject = str(raw.get("subject") or "").strip()
    body = str(raw.get("body") or "").replace("\r\n","\n").replace("\r","\n")
    reply = str(raw.get("reply_to") or "").strip()
    recipients = list(dict.fromkeys(x.strip() for x in re.split("[;,]",to) if x.strip()))
    if len(to)>2000 or any(ord(c)<32 for c in to) or not 1<=len(recipients)<=10 or not all(valid_address(x) for x in recipients):
        raise ValueError("Bitte 1 bis 10 gültige E-Mail-Adressen eingeben, getrennt durch Komma oder Semikolon.")
    if not subject or len(subject)>255 or any(ord(c)<32 for c in subject):
        raise ValueError("Bitte einen gültigen Betreff eingeben (max. 255 Zeichen).")
    if not body.strip() or len(body)>30000 or any(ord(c)<32 and c not in "\n\t" for c in body):
        raise ValueError("Bitte einen gültigen Nachrichtentext eingeben (max. 30.000 Zeichen).")
    if reply and reply not in {a for a,_ in reply_choices(user)}:
        raise ValueError("Antwortadresse nicht im eigenen Profil vorhanden. Bitte erneut auswählen.")
    return ", ".join(recipients),subject,body,reply or None


def send(cfg,to,subject,body,reply):
    """Use TAKT's central SMTP/IMAP transport. Return accepted/partial/failed/unknown.

    A dropped connection during DATA is ambiguous; never retry automatically.
    """
    if not notify.mail_configured(cfg):
        return "failed"
    try:
        msg = notify._build(cfg,to,subject,body,reply_to=reply,kind="kita_request")
        server = notify._smtp_connect(cfg)
    except (ValueError,notify.MailError,OSError,smtplib.SMTPException):
        return "failed"
    try:
        refused = server.send_message(msg)
    except (smtplib.SMTPRecipientsRefused,smtplib.SMTPSenderRefused,smtplib.SMTPDataError):
        return "failed"
    except (OSError,smtplib.SMTPException):
        return "unknown"
    finally:
        try:
            server.quit()
        except Exception:
            pass
    try:
        notify._save_to_sent(cfg,msg)
    except Exception:
        pass
    return "partial" if refused else "sent"
