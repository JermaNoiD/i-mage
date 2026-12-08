"""Email: share links through a real (tiny, local) SMTP server, recipient parsing, and the admin endpoints."""
import email
import email.policy
import socketserver
import threading
from datetime import datetime, timedelta, timezone

import pytest

from i_mage.mail import MailError, parse_recipients, share_message
from test_admin import Api, api, app, cfg, csrf, services, setup_account  # noqa: F401


class _SMTP(socketserver.StreamRequestHandler):
    """Just enough SMTP to receive messages (and require AUTH when the server says so)."""

    def reply(self, line):
        self.wfile.write((line + '\r\n').encode())

    def handle(self):
        srv = self.server
        self.reply('220 test ESMTP')
        rcpts, authed = [], False
        while True:
            line = self.rfile.readline().decode().rstrip('\r\n')
            if not line:
                return
            cmd = line.split(' ', 1)[0].upper()
            if cmd in ('EHLO', 'HELO'):
                self.wfile.write(b'250-test\r\n' + (b'250-AUTH PLAIN\r\n' if srv.password else b'') + b'250 SIZE 100000000\r\n')
            elif cmd == 'AUTH':
                import base64
                creds = base64.b64decode(line.split()[-1]).split(b'\0')
                authed = creds[1:] == [srv.user.encode(), srv.password.encode()]
                self.reply('235 ok' if authed else '535 bad credentials')
            elif cmd == 'MAIL':
                if srv.password and not authed:
                    self.reply('530 auth required')
                else:
                    rcpts = []
                    self.reply('250 ok')
            elif cmd == 'RCPT':
                rcpts.append(line.split(':', 1)[1].strip('<> '))
                self.reply('250 ok')
            elif cmd == 'DATA':
                self.reply('354 go')
                data = []
                while True:
                    ln = self.rfile.readline()
                    if ln in (b'.\r\n', b'.\n', b''):
                        break
                    data.append(ln[1:] if ln.startswith(b'..') else ln)
                srv.received.append((rcpts, email.message_from_bytes(b''.join(data), policy=email.policy.default)))
                self.reply('250 queued')
            elif cmd == 'QUIT':
                self.reply('221 bye')
                return
            else:
                self.reply('250 ok')


@pytest.fixture
def smtp():
    srv = socketserver.ThreadingTCPServer(('127.0.0.1', 0), _SMTP)
    srv.daemon_threads = True
    srv.received, srv.user, srv.password = [], '', ''
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def configure(api, smtp, **extra):
    values = {'smtp.host': '127.0.0.1', 'smtp.port': smtp.server_address[1], 'smtp.security': 'none',
              'smtp.from': 'Jermanoid Photography <photos@example.com>'}
    values.update(extra)
    api.send('PATCH', '/api/settings', {'values': values})


def test_parse_recipients():
    assert parse_recipients('A@x.com, b@y.org;a@x.com\nc@z.io') == ['a@x.com', 'b@y.org', 'c@z.io']
    for bad in ('', 'nobody', 'a@b', 'x@y.com, <evil>'):
        with pytest.raises(MailError):
            parse_recipients(bad)
    with pytest.raises(MailError, match='At most'):
        parse_recipients(' '.join(f'p{i}@x.com' for i in range(21)))


def test_share_message_never_holds_the_password():
    subj, text, html = share_message('Jermanoid', 'Smith <Wedding>', 'https://p.example.com/shares/abc/#k=KEY',
                                     '2027-01-07T12:00:00+00:00', True, 'Hi Sam,\n\nhere they are.')
    assert subj == 'Smith <Wedding> · Jermanoid' and 'https://p.example.com/shares/abc/#k=KEY' in text
    assert 'password, which you will get separately' in text and 'January 7, 2027' in text
    assert 'Smith &lt;Wedding&gt;' in html and '<Wedding>' not in html  # escaped
    assert text.startswith('Hi Sam,')


def test_test_email_and_share_email(api, cfg, services, smtp):
    h = {'X-CSRF-Token': csrf(api.c)}
    r = api.c.post('/api/email/test', json={'to': 'me@example.com'}, headers=h)
    assert r.status_code == 400 and 'not set up' in r.get_json()['error']
    configure(api, smtp)
    assert api.post('/api/email/test', {'to': 'me@example.com'})['sent'] == ['me@example.com']
    [(rcpts, msg)] = smtp.received
    assert rcpts == ['me@example.com'] and msg['From'] == 'Jermanoid Photography <photos@example.com>'
    with open(f'{cfg.config_dir}/site.yaml', 'w') as f:
        f.write('title: Jermanoid\nbase_url: https://photos.example.com\n')
    sh = services.shares.create('clients/smith', (datetime.now(timezone.utc) + timedelta(days=5)).isoformat(),
                                title='Smith Family', password='longenough1')
    r = api.post(f'/api/shares/{sh.id}/email', {'to': 'sam@example.com, kim@example.com', 'message': 'Enjoy!'})
    assert r['sent'] == ['sam@example.com', 'kim@example.com']
    got = smtp.received[1:]
    assert [rc for rc, _ in got] == [['sam@example.com'], ['kim@example.com']]  # one message each
    msg = got[0][1]
    assert msg['To'] == 'sam@example.com' and msg['Subject'] == 'Smith Family · Jermanoid'
    text = msg.get_body(('plain',)).get_content()
    assert sh.url('https://photos.example.com') in text and 'Enjoy!' in text and 'longenough1' not in text
    assert any(p.get_content_type() == 'text/html' for p in msg.walk())
    sh.revoked = datetime.now(timezone.utc).isoformat()
    services.shares.save(sh)
    r = api.c.post(f'/api/shares/{sh.id}/email', json={'to': 'sam@example.com'}, headers=h)
    assert r.status_code == 400 and 'ended' in r.get_json()['error']


def test_login_needs_the_env_password(api, cfg, services, smtp):
    smtp.user, smtp.password = 'mailer', 'right-password'
    configure(api, smtp, **{'smtp.username': 'mailer'})
    h = {'X-CSRF-Token': csrf(api.c)}
    r = api.c.post('/api/email/test', json={'to': 'me@example.com'}, headers=h)
    assert r.status_code == 400 and 'SMTP_PASSWORD' in r.get_json()['error']
    services.mailer.password = 'wrong'
    r = api.c.post('/api/email/test', json={'to': 'me@example.com'}, headers=h)
    assert r.status_code == 400 and 'refused the user name or password' in r.get_json()['error']
    services.mailer.password = 'right-password'
    assert api.post('/api/email/test', {'to': 'me@example.com'})['sent'] == ['me@example.com']
    # the password is never part of the settings the admin stores or shows
    assert 'right-password' not in str(api.get('/api/settings'))


def test_unreachable_server_is_a_clear_error(api, smtp):
    configure(api, smtp, **{'smtp.port': 1})
    r = api.c.post('/api/email/test', json={'to': 'me@example.com'}, headers={'X-CSRF-Token': csrf(api.c)})
    assert r.status_code == 400 and 'Could not send through 127.0.0.1:1' in r.get_json()['error']
