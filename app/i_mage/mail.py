"""Email: send a share's link to clients through your own SMTP server (Settings -> Email).

Server, port, security, user name and From address are admin settings; the password, if the server needs one,
only comes from SMTP_PASSWORD in the environment (.env), so it is never stored in or shown by the admin.
Each recipient gets their own message (nobody sees the others' addresses). A share's password is never put in
an email: send it some other way.
"""
from __future__ import annotations

import html
import re
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

ADDRESS = re.compile(r'^[^@\s<>,;"]+@[^@\s<>,;"]+\.[^@\s<>,;"]+$')
MAX_RECIPIENTS = 20


class MailError(ValueError):
    pass


def parse_recipients(text: str) -> list[str]:
    parts = [p.strip() for p in re.split(r'[,;\s]+', str(text or '')) if p.strip()]
    if not parts:
        raise MailError('Add at least one email address.')
    bad = [p for p in parts if not ADDRESS.match(p)]
    if bad:
        raise MailError(f'Not an email address: {bad[0]}')
    out = list(dict.fromkeys(p.lower() for p in parts))
    if len(out) > MAX_RECIPIENTS:
        raise MailError(f'At most {MAX_RECIPIENTS} addresses at a time.')
    return out


class Mailer:
    def __init__(self, settings, password: str = ''):
        self.settings = settings  # AppSettings
        self.password = password

    def get(self, key: str):
        return self.settings.get('smtp.' + key)

    @property
    def enabled(self) -> bool:
        return bool(self.get('host') and self.get('from'))

    def missing(self) -> list[str]:
        return [label for key, label in (('host', 'server'), ('from', 'From address')) if not self.get(key)]

    def send(self, to: list[str], subject: str, text: str, html_body: str = '') -> None:
        if not self.enabled:
            raise MailError(f'Email is not set up: fill in the {" and ".join(self.missing())} in Settings → Email.')
        sender = self.get('from')
        name, addr = parseaddr(sender)
        if not ADDRESS.match(addr or ''):
            raise MailError(f'The From address "{sender}" is not an email address.')
        host, port, security = self.get('host'), self.get('port'), self.get('security')
        try:
            if security == 'ssl':
                smtp = smtplib.SMTP_SSL(host, port, timeout=20, context=ssl.create_default_context())
            else:
                smtp = smtplib.SMTP(host, port, timeout=20)
            with smtp:
                smtp.ehlo()
                if security == 'starttls':
                    smtp.starttls(context=ssl.create_default_context())
                    smtp.ehlo()
                user = self.get('username')
                if user:
                    if not self.password:
                        raise MailError('A user name is set but SMTP_PASSWORD is not: add it to the admin\'s .env.')
                    smtp.login(user, self.password)
                for rcpt in to:  # one message each: recipients never see each other
                    msg = EmailMessage()
                    msg['From'] = formataddr((name, addr)) if name else addr
                    msg['To'] = rcpt
                    msg['Subject'] = subject
                    msg['Message-ID'] = make_msgid(domain=addr.split('@', 1)[1])
                    if self.get('reply_to'):
                        msg['Reply-To'] = self.get('reply_to')
                    msg.set_content(text)
                    if html_body:
                        msg.add_alternative(html_body, subtype='html')
                    smtp.send_message(msg)
        except MailError:
            raise
        except smtplib.SMTPAuthenticationError as e:
            raise MailError('The mail server refused the user name or password.') from e
        except smtplib.SMTPRecipientsRefused as e:
            raise MailError(f'The mail server refused {", ".join(e.recipients)}.') from e
        except (smtplib.SMTPException, OSError, ssl.SSLError) as e:
            raise MailError(f'Could not send through {host}:{port}: {e}') from e


def share_message(site_title: str, share_title: str, url: str, expires: str | None, has_password: bool,
                  message: str = '') -> tuple[str, str, str]:
    """(subject, text, html) for a share link."""
    subject = f'{share_title} · {site_title}' if share_title else f'Photos from {site_title}'
    until = ''
    if expires:
        from datetime import datetime
        until = datetime.fromisoformat(expires).strftime('%B %-d, %Y')
    lines = []
    if message.strip():
        lines += [message.strip(), '']
    lines += [f'{site_title} shared a private photo gallery with you' + (f': {share_title}' if share_title else '') + '.',
              '', url, '']
    if has_password:
        lines.append('It also needs a password, which you will get separately.')
    if until:
        lines.append(f'The link works until {until}.')
    lines += ['', 'Open the whole link, including everything after the "#": that part is the key, and it never '
              'leaves your browser.']
    text = '\n'.join(lines)
    e = html.escape
    note = ''.join(f'<p>{e(p)}</p>' for p in message.strip().split('\n\n') if p.strip()) if message.strip() else ''
    extra = []
    if has_password:
        extra.append('It also needs a password, which you will get separately.')
    if until:
        extra.append(f'The link works until {e(until)}.')
    html_body = (
        '<!doctype html><html><body style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;'
        'color:#222;line-height:1.5;max-width:36rem">'
        f'{note}<p>{e(site_title)} shared a private photo gallery with you'
        + (f': <strong>{e(share_title)}</strong>' if share_title else '') + '.</p>'
        f'<p><a href="{e(url, quote=True)}" style="display:inline-block;padding:.6rem 1.1rem;background:#222;'
        f'color:#fff;border-radius:6px;text-decoration:none">Open the gallery</a></p>'
        + ''.join(f'<p style="color:#555">{x}</p>' for x in extra)
        + f'<p style="color:#777;font-size:.85rem">Or copy this link (all of it):<br>{e(url)}</p></body></html>')
    return subject, text, html_body
