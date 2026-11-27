
"""OPEN CLIENT visual-only relay."""
import os, re, time, threading, hmac, uuid, secrets, hashlib, json
from collections import deque
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOMS = {}
LOCK = threading.Lock()
TTL = 12
EVENT_TTL = 4
MAX_PLAYERS = 128
MAX_ROOMS = 256
KEY = os.environ.get('OC_SYNC_KEY', '')

AUTH_LOCK = threading.Lock()
CHALLENGES = {}
AUTH_CALLS = deque()
VERIFY_SLOTS = threading.BoundedSemaphore(8)
CHALLENGE_TTL = 90
TICKET_TTL = 8 * 3600
MAX_CHALLENGES = 256

def new_challenge():
    now = time.monotonic()
    with AUTH_LOCK:
        for c in list(CHALLENGES):
            if CHALLENGES[c] <= now:
                del CHALLENGES[c]
        while AUTH_CALLS and now - AUTH_CALLS[0] >= 60:
            AUTH_CALLS.popleft()
        if len(AUTH_CALLS) >= 120 or len(CHALLENGES) >= MAX_CHALLENGES:
            raise OverflowError()
        challenge = secrets.token_hex(20)
        CHALLENGES[challenge] = now + CHALLENGE_TTL
        AUTH_CALLS.append(now)
        return challenge

def verified_profile(name, challenge):
    url = 'https://sessionserver.mojang.com/session/minecraft/hasJoined?' + urlencode({
        'username': name,
        'serverId': challenge
    })
    try:
        with urlopen(Request(url, headers={'Accept': 'application/json'}), timeout=5) as r:
            if r.status == 204:
                return None
            if r.status != 200:
                raise ConnectionError('session service unavailable')
            raw = r.read(16385)
            if len(raw) > 16384:
                raise ConnectionError('oversized profile')
            profile = json.loads(raw)
    except HTTPError as e:
        if e.code in (204, 404):
            return None
        raise ConnectionError('session service unavailable') from None
    except (URLError, TimeoutError, ValueError):
        raise ConnectionError('session service unavailable') from None

    if not isinstance(profile, dict) or str(profile.get('name', '')).lower() != name.lower():
        return None

    ident = profile.get('id', '')
    if not isinstance(ident, str) or not re.fullmatch('[a-fA-F0-9]{32}', ident):
        return None

    return str(uuid.UUID(hex=ident))

def sign_ticket(player):
    payload = 'oc2.' + player.replace('-', '') + '.' + str(int(time.time()) + TICKET_TTL) + '.' + secrets.token_hex(16)
    return payload + '.' + hmac.new(KEY.encode(), payload.encode('ascii'), hashlib.sha256).hexdigest()

def ticket_player(ticket):
    if not KEY or not re.fullmatch(r'oc2\.[a-f0-9]{32}\.[0-9]{1,12}\.[a-f0-9]{32}\.[a-f0-9]{64}', ticket):
        return None

    version, ident, expiry, nonce, signature = ticket.split('.')
    expected = hmac.new(KEY.encode(), ticket.rsplit('.', 1)[0].encode('ascii'), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(expected, signature) or int(expiry) <= time.time():
        return None

    return str(uuid.UUID(hex=ident))

def authenticate(body):
    fields = body.split('\n')
    if len(fields) != 2:
        raise ValueError('bad auth')

    challenge, name = fields

    if not re.fullmatch('[a-f0-9]{40}', challenge) or not re.fullmatch('[A-Za-z0-9_]{3,16}', name):
        raise ValueError('bad auth')

    if not VERIFY_SLOTS.acquire(False):
        raise OverflowError()

    try:
        with AUTH_LOCK:
            expiry = CHALLENGES.pop(challenge, 0)

        if expiry <= time.monotonic():
            raise PermissionError('invalid challenge')

        player = verified_profile(name, challenge)

        if player is None:
            raise PermissionError('not verified')

        return sign_ticket(player)
    finally:
        VERIFY_SLOTS.release()

SLOTS = [set(s.split()) for s in (
    'none snow_mountain_cape doggo_cape premium_gold_cape femboy_cape',
    'none bunny_ears_black bunny_ears_white bunny_ears_pink',
    'none pixel_shades open_vision rose_glasses gold_glasses',
    'none wizard_hat propeller_hat kitty_hat',
    'none black_cat_tail rabbit_tail femboy_tail',
    'none wings_normal wings_gold'
)]

EMOTES = set('wave shy clap confused take_the_l twerking dance salute face_palm head_itching'.split())

def exchange(body, now):
    fields = body.split('\n')

    if len(fields) != 6:
        raise ValueError('bad request')

    room, player, session, outfit, event, emote = fields

    if not re.fullmatch('[a-f0-9]{64}', room) or not re.fullmatch('[a-f0-9]{32}', session):
        raise ValueError('bad session')

    if str(uuid.UUID(player)) != player:
        raise ValueError('bad player')

    slots = outfit.split(':')

    if len(slots) != 6 or any(x not in allowed for x, allowed in zip(slots, SLOTS)):
        raise ValueError('bad outfit')

    if (event or emote) and (not re.fullmatch('[a-f0-9]{32}', event) or emote not in EMOTES):
        raise ValueError('bad emote')

    with LOCK:
        for r in list(ROOMS):
            for p in list(ROOMS[r]):
                if now - ROOMS[r][p]['seen'] > TTL:
                    del ROOMS[r][p]
            if not ROOMS[r]:
                del ROOMS[r]

        if room not in ROOMS and len(ROOMS) >= MAX_ROOMS:
            raise OverflowError()

        peers = ROOMS.setdefault(room, {})
        old = peers.get(player)

        if old and old['session'] != session:
            raise PermissionError('player already active')

        if old is None and len(peers) >= MAX_PLAYERS:
            raise OverflowError()

        if old and now - old['seen'] < 0.20:
            raise OverflowError()

        state = old or {
            'session': session,
            'event': '',
            'emote': '',
            'event_at': 0
        }

        state.update(seen=now, outfit=outfit)

        if event and event != state['event']:
            state.update(event=event, emote=emote, event_at=now)

        peers[player] = state
        lines = []

        for p, s in peers.items():
            if p == player:
                continue

            active = now - s['event_at'] <= EVENT_TTL and bool(s['event'])

            lines.append('\t'.join((
                p,
                s['outfit'],
                s['event'] if active else '',
                s['emote'] if active else ''
            )))

        return '\n'.join(lines)

class Handler(BaseHTTPRequestHandler):

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        pass

    def reply(self, status, body=''):
        data = body.encode('ascii')
        self.send_response(status)
        self.send_header('Content-Type', 'text/plain; charset=us-ascii')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if urlsplit(self.path).path in ('/', '/health', '/health/'):
            self.reply(200, 'OPEN CLIENT visual relay v2')
        else:
            self.reply(404)

    def do_POST(self):
        path = urlsplit(self.path).path

        if path not in ('/v2/challenge', '/v2/auth', '/v2/sync'):
            return self.reply(404)

        try:
            n = int(self.headers.get('Content-Length', '0'))

            if n < 0 or n > 1024:
                return self.reply(413)

            if path == '/v2/challenge':
                if n != 0:
                    return self.reply(400)
                return self.reply(200, new_challenge())

            if not n:
                return self.reply(400)

            if path == '/v2/auth':
                return self.reply(
                    200,
                    authenticate(self.rfile.read(n).decode('ascii'))
                )

            header = self.headers.get('Authorization', '')
            player = ticket_player(header[7:]) if header.startswith('Bearer ') else None

            if player is None:
                return self.reply(401)

            body = self.rfile.read(n).decode('ascii')
            fields = body.split('\n')

            if len(fields) != 6:
                return self.reply(400)

            if fields[1] != player:
                return self.reply(403)

            result = exchange(body, time.monotonic())
            self.reply(200, result)

        except (ValueError, UnicodeError):
            self.reply(400)
        except PermissionError:
            self.reply(401 if path == '/v2/auth' else 409)
        except OverflowError:
            self.reply(429)
        except (ConnectionError, TimeoutError):
            self.reply(503)

class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args):
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(*args)

    def process_request(self, request, address):
        if not self.slots.acquire(False):
            self.shutdown_request(request)
            return

        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.slots.release()

if __name__ == '__main__':
    if len(KEY) < 24:
        raise SystemExit(
            'Set OC_SYNC_KEY to a random server signing secret of at least 24 characters.'
        )

    Server((
        os.environ.get('OC_BIND', '127.0.0.1'),
        int(os.environ.get('PORT', '8080'))
    ), Handler).serve_forever()
