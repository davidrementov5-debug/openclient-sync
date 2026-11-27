"""OPEN CLIENT visual-only relay. Run behind an HTTPS reverse proxy, no persistent storage."""
import os, re, time, threading, hmac, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
ROOMS = {}; LOCK = threading.Lock(); TTL = 12; EVENT_TTL = 4; MAX_PLAYERS = 128; MAX_ROOMS = 256
KEY = os.environ.get('OC_SYNC_KEY', '')
SLOTS = [set(s.split()) for s in (
    'none snow_mountain_cape doggo_cape premium_gold_cape femboy_cape',
    'none bunny_ears_black bunny_ears_white bunny_ears_pink',
    'none pixel_shades open_vision rose_glasses gold_glasses',
    'none wizard_hat propeller_hat kitty_hat', 'none black_cat_tail rabbit_tail femboy_tail', 'none wings_normal wings_gold')]
EMOTES=set('wave shy clap confused take_the_l twerking dance salute face_palm head_itching'.split())
def exchange(body, now):
    fields=body.split('\n')
    if len(fields)!=6: raise ValueError('bad request')
    room, player, session, outfit, event, emote=fields
    if not re.fullmatch('[a-f0-9]{64}',room) or not re.fullmatch('[a-f0-9]{32}',session): raise ValueError('bad session')
    if str(uuid.UUID(player))!=player: raise ValueError('bad player')
    slots=outfit.split(':')
    if len(slots)!=6 or any(x not in allowed for x,allowed in zip(slots,SLOTS)): raise ValueError('bad outfit')
    if (event or emote) and (not re.fullmatch('[a-f0-9]{32}',event) or emote not in EMOTES): raise ValueError('bad emote')
    with LOCK:
        for r in list(ROOMS):
            for p in list(ROOMS[r]):
                if now-ROOMS[r][p]['seen']>TTL: del ROOMS[r][p]
            if not ROOMS[r]: del ROOMS[r]
        if room not in ROOMS and len(ROOMS)>=MAX_ROOMS: raise OverflowError()
        peers=ROOMS.setdefault(room,{})
        old=peers.get(player)
        if old and old['session']!=session: raise PermissionError('player already active')
        if old is None and len(peers)>=MAX_PLAYERS: raise OverflowError()
        if old and now-old['seen']<0.20: raise OverflowError()
        state=old or {'session':session,'event':'','emote':'','event_at':0}
        state.update(seen=now,outfit=outfit)
        if event and event!=state['event']: state.update(event=event,emote=emote,event_at=now)
        peers[player]=state
        lines=[]
        for p,s in peers.items():
            if p==player: continue
            active=now-s['event_at']<=EVENT_TTL and bool(s['event'])
            lines.append('\t'.join((p,s['outfit'],s['event'] if active else '',s['emote'] if active else '')))
        return '\n'.join(lines)
class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup(); self.connection.settimeout(5)
    def log_message(self,*args): pass
    def reply(self,status,body=''):
        data=body.encode('ascii'); self.send_response(status); self.send_header('Content-Type','text/plain; charset=us-ascii'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self): self.reply(200,'OPEN CLIENT visual relay v1') if self.path.split('?')[0] in ('/', '/health', '/health/') else self.reply(404)
    def do_POST(self):
        if self.path!='/v1/sync': return self.reply(404)
        if not KEY or not hmac.compare_digest(self.headers.get('Authorization','').encode(),('Bearer '+KEY).encode()): return self.reply(401)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=1024: return self.reply(413)
            result=exchange(self.rfile.read(n).decode('ascii'),time.monotonic()); self.reply(200,result)
        except (ValueError,UnicodeError): self.reply(400)
        except PermissionError: self.reply(409)
        except OverflowError: self.reply(429)
class Server(ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,*args): self.slots=threading.BoundedSemaphore(32); super().__init__(*args)
    def process_request(self,request,address):
        if not self.slots.acquire(False): self.shutdown_request(request); return
        try: super().process_request(request,address)
        except BaseException: self.slots.release(); raise
    def process_request_thread(self,*args):
        try: super().process_request_thread(*args)
        finally: self.slots.release()
if __name__=='__main__':
    if len(KEY)<24: raise SystemExit('Set OC_SYNC_KEY to a random key of at least 24 characters.')
    Server((os.environ.get('OC_BIND','127.0.0.1'),int(os.environ.get('PORT','8080'))),Handler).serve_forever()
