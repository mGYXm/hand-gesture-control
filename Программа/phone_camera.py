"""Private LAN HTTPS camera receiver. Only the newest JPEG is retained in memory."""
import hmac
import ipaddress
import secrets
import socket
import ssl
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

MAX_FRAME = 4_000_000
MAX_FRAME_SIDE = 1280


def local_addresses():
    addresses = set()
    try:
        addresses.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    # UDP connect chooses the active interface without sending a packet.
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 9))
            preferred = sock.getsockname()[0]
            addresses.add(preferred)
    except OSError:
        preferred = ''
    addresses = [a for a in addresses if not a.startswith('127.') and a != '0.0.0.0']
    def rank(address):
        # VPN/TUN often owns the default route. Prefer the home LAN address
        # to a virtual gateway when choosing the single phone endpoint.
        network = (0 if address.startswith('192.168.') else
                   1 if address.startswith('10.') else
                   2 if ipaddress.ip_address(address).is_private else 3)
        return network, address.endswith('.1'), address != preferred, address
    return sorted(addresses, key=rank)[:1] or ['127.0.0.1']


def certificate(directory, addresses):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Жестофуфелинатор')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=7))
            .add_extension(x509.SubjectAlternativeName(
                [x509.DNSName('localhost')] + [x509.IPAddress(ipaddress.ip_address(a))
                                              for a in set(addresses+['127.0.0.1'])]), critical=False)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = Path(directory)/'cert.pem', Path(directory)/'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                         serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
    return str(cert_path), str(key_path)


class CameraServer(ThreadingHTTPServer):
    daemon_threads = True

    def get_request(self):
        sock, addr = super().get_request()
        sock.settimeout(4)
        try:
            return self.tls.wrap_socket(sock, server_side=True), addr
        except Exception:
            sock.close()
            raise


class PhoneCamera:
    def __init__(self):
        self.lock = threading.Lock()
        self.frame = None
        self.received_at = 0.
        self.sequence = 0
        self.server = None
        self.temp = None
        self.token = secrets.token_urlsafe(24)

    def start(self, host='0.0.0.0', port=8765):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(4)

            def log_message(self, *_):
                pass  # Never put the session token in an access log.

            def respond(self, code, body=b'', content_type='text/plain; charset=utf-8'):
                self.send_response(code)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(len(body)))
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('X-Content-Type-Options', 'nosniff')
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(body)

            def authorized(self):
                token = parse_qs(urlsplit(self.path).query).get('token', [''])[0]
                return hmac.compare_digest(token, owner.token)

            def do_GET(self):
                if not self.authorized():
                    return self.respond(403, 'Откройте QR-код из приложения на компьютере.'.encode())
                if urlsplit(self.path).path != '/':
                    return self.respond(404)
                self.respond(200, (Path(__file__).parent/'phone.html').read_bytes(), 'text/html; charset=utf-8')

            def do_POST(self):
                if not self.authorized():
                    return self.respond(403)
                if urlsplit(self.path).path != '/frame':
                    return self.respond(404)
                try:
                    length = int(self.headers.get('Content-Length', '0'))
                except ValueError:
                    return self.respond(400)
                if not 0 < length <= MAX_FRAME:
                    return self.respond(413)
                if self.headers.get('Content-Type', '').split(';')[0] != 'image/jpeg':
                    return self.respond(415)
                data = self.rfile.read(length)
                if len(data) != length or not data.startswith(b'\xff\xd8'):
                    return self.respond(400)
                try:
                    # Check dimensions before allocating the decoded pixel buffer.
                    from io import BytesIO
                    from PIL import Image
                    with Image.open(BytesIO(data)) as image:
                        if image.width > MAX_FRAME_SIDE or image.height > MAX_FRAME_SIDE:
                            return self.respond(413)
                    frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                    if frame is None:
                        return self.respond(400)
                except Exception:
                    return self.respond(400)
                with owner.lock:
                    owner.frame = frame
                    owner.received_at = time.monotonic()
                    owner.sequence += 1
                self.respond(204)

        addresses = local_addresses()
        self.temp = tempfile.TemporaryDirectory(prefix='gesture-camera-')
        try:
            cert_path, key_path = certificate(self.temp.name, addresses)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(cert_path, key_path)
            self.server = CameraServer((host, port), Handler)
            self.server.tls = context
            self.thread = threading.Thread(target=self.server.serve_forever,
                                           kwargs={'poll_interval': .05}, daemon=True)
            self.thread.start()
            actual_port = self.server.server_address[1]
            return [f'https://{a}:{actual_port}/?token={self.token}' for a in addresses]
        except Exception:
            if self.server:
                self.server.server_close()
                self.server = None
            self.temp.cleanup()
            raise

    def latest(self, previous=-1):
        with self.lock:
            if self.sequence == previous or self.frame is None:
                return None
            return self.sequence, self.received_at, self.frame.copy()

    def close(self):
        if self.server:
            server, self.server = self.server, None
            server.shutdown()
            server.server_close()
            self.thread.join(timeout=2)
        if self.temp:
            self.temp.cleanup()
            self.temp = None

