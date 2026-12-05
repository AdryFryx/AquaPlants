import http.client
import json
from email.utils import parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend


class BrevoEmailBackend(BaseEmailBackend):
    """Backend de correo por API HTTP de Brevo (puerto 443, sin bloqueo SMTP en Render)."""

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        api_key = getattr(settings, 'BREVO_API_KEY', '')
        if not api_key:
            if not self.fail_silently:
                raise RuntimeError('BREVO_API_KEY no está configurada.')
            return 0

        sent_count = 0
        for message in email_messages:
            name, addr = parseaddr(message.from_email or settings.DEFAULT_FROM_EMAIL)
            sender = {'email': addr}
            if name:
                sender['name'] = name

            payload = {
                'sender': sender,
                'to': [{'email': r} for r in message.to],
                'subject': message.subject,
                'textContent': message.body,
            }

            conn = http.client.HTTPSConnection('api.brevo.com', timeout=10)
            try:
                conn.request(
                    'POST',
                    '/v3/smtp/email',
                    body=json.dumps(payload).encode('utf-8'),
                    headers={
                        'accept': 'application/json',
                        'content-type': 'application/json',
                        'api-key': api_key,
                    },
                )
                resp = conn.getresponse()
                resp_body = resp.read().decode('utf-8', errors='ignore')
                if resp.status >= 400:
                    if not self.fail_silently:
                        raise RuntimeError(f'Brevo API error {resp.status}: {resp_body}')
                else:
                    sent_count += 1
            finally:
                conn.close()

        return sent_count