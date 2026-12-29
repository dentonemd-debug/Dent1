"""HTTP handler for one stage of the separation (Vercel Python function).

The browser posts a ticket issued by 1lab: {"p": <json payload>, "s": <hmac>}.
Payload: job, stage, k (tile), exp, label, get{name: presigned GET url}, put{name: presigned PUT url}, headers{...}.
The function downloads its inputs from Blob, runs the engine in a subprocess, uploads its outputs, answers a small JSON.
No Blob token is needed here: every file access is a short-lived signed link made by 1lab.
"""
import hashlib, hmac, json, os, shutil, subprocess, sys, time, urllib.request
from http.server import BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
SECRET = os.environ.get('SEP_SECRET', '').encode()
ORIGINS = [o.strip() for o in os.environ.get('SEP_ORIGINS', 'https://1lab.md,https://www.1lab.md').split(',') if o.strip()]
TIMEOUT = {'analyze': 240, 'tile': 700, 'assemble': 700}


def _verify(body):
    p, s = body.get('p', ''), body.get('s', '')
    if not SECRET or not hmac.compare_digest(hmac.new(SECRET, p.encode(), hashlib.sha256).hexdigest(), s):
        raise PermissionError('ticket invalid')
    p = json.loads(p)
    if p.get('exp', 0) < time.time():
        raise PermissionError('ticket expired')
    return p


def _get(url, path):
    with urllib.request.urlopen(urllib.request.Request(url), timeout=120) as r, open(path, 'wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)


def _put(url, path, headers):
    with open(path, 'rb') as f:
        data = f.read()
    req = urllib.request.Request(url, data=data, method='PUT', headers=dict(headers, **{'content-type': 'application/octet-stream'}))
    with urllib.request.urlopen(req, timeout=180) as r:
        r.read()


PARAM_KEYS = {'gap', 'taper', 'zmin', 'zmin_ling', 'minw', 'lip', 'crest_off', 'mz'}


def _run(args, timeout):
    # Pe Vercel, pachetele mari (numpy, scipy, trimesh…) se instalează la pornire într-un dosar aparte, adăugat
    # doar în sys.path-ul procesului curent: subprocesul trebuie să primească același drum (fără -I, care îl ignoră).
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(p for p in sys.path if p), PYTHONNOUSERSITE='1')
    r = subprocess.run([sys.executable, '-s'] + args, capture_output=True, text=True, timeout=timeout, env=env)
    if r.returncode != 0:
        raise RuntimeError((r.stdout[-1500:] + '\n' + r.stderr[-2500:]).strip())
    return r.stdout


def run_stage(stage, k, p):
    work = os.path.join(os.environ.get('TMPDIR', '/tmp'), 'sep_%s_%s%s' % (p['job'], stage, '' if k is None else k))
    shutil.rmtree(work, ignore_errors=True); os.makedirs(work)
    G, P, H = p['get'], p['put'], p.get('headers', {})
    eng = os.path.join(HERE, 'engine.py')
    t0 = time.time(); out = {}
    try:
        if stage == 'analyze':
            _get(G['wax'], os.path.join(work, 'in.stl'))
            extra = []
            for k_, v_ in (p.get('params') or {}).items():      # setările din Split Bar (validate și în 1lab)
                if k_ in PARAM_KEYS:
                    extra += ['--' + k_, '%g' % float(v_)]
            if G.get('gum'):
                _get(G['gum'], os.path.join(work, 'gum.stl'))
                extra += ['--gum', os.path.join(work, 'gum.stl')]
            log = _run([eng, 'analyze', os.path.join(work, 'in.stl'), work, '--tiles', '4'] + extra, TIMEOUT['analyze'])
            for nm in ('ctx.pkl', '_w.stl'):
                _put(P[nm], os.path.join(work, nm), H)
            out['implants'] = sum(1 for l in log.splitlines() if l.strip().startswith('platform at'))
        elif stage == 'tile':
            for nm in ('ctx.pkl', '_w.stl'):
                _get(G[nm], os.path.join(work, nm))
            _run([eng, 'tile', work, str(k)], TIMEOUT['tile'])
            _put(P['tile'], os.path.join(work, 'tile_%d.npz' % k), H)
        elif stage == 'assemble':
            for nm in ('ctx.pkl', '_w.stl', 'tile_0.npz', 'tile_1.npz', 'tile_2.npz', 'tile_3.npz'):
                _get(G[nm], os.path.join(work, nm))
            _run([eng, 'assemble', work], TIMEOUT['assemble'])
            _run([os.path.join(HERE, 'finish.py'), work, p.get('label', '')], 300)
            for nm in ('result.zip', 'preview.json', 'report.json'):
                _put(P[nm], os.path.join(work, nm), H)
            out['report'] = json.load(open(os.path.join(work, 'report.json')))
        else:
            raise ValueError('stage')
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out['seconds'] = round(time.time() - t0, 1)
    return out


def make_handler(stage, k=None):
    class handler(BaseHTTPRequestHandler):
        def _cors(self):
            o = self.headers.get('origin', '')
            if o in ORIGINS:
                self.send_header('access-control-allow-origin', o)
                self.send_header('vary', 'origin')
                self.send_header('access-control-allow-methods', 'POST, OPTIONS')
                self.send_header('access-control-allow-headers', 'content-type')
                self.send_header('access-control-max-age', '600')

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code); self._cors()
            self.send_header('content-type', 'application/json'); self.send_header('content-length', str(len(b)))
            self.send_header('cache-control', 'no-store'); self.end_headers(); self.wfile.write(b)

        def do_OPTIONS(self):
            self.send_response(204); self._cors(); self.end_headers()

        def do_GET(self):
            self._send(200, {'ok': True, 'stage': stage, 'k': k})

        def do_POST(self):
            try:
                n = int(self.headers.get('content-length') or 0)
                body = json.loads(self.rfile.read(min(n, 200000)) or b'{}')
                p = _verify(body)
                if p.get('stage') != stage or (k is not None and int(p.get('k', -1)) != k):
                    raise PermissionError('ticket for another stage')
                self._send(200, dict(ok=True, **run_stage(stage, k, p)))
            except PermissionError as e:
                self._send(403, {'ok': False, 'error': str(e)})
            except Exception as e:  # noqa: BLE001
                self._send(500, {'ok': False, 'error': '%s: %s' % (type(e).__name__, str(e)[-3000:])})
    return handler
