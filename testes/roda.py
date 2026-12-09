#!/usr/bin/env python3
"""Os testes do CinzaNet: o servidor da Cinza (testes/servidor.cinza) atendendo requisições do
Python, e o cliente da Cinza (testes/cliente.cinza) contra um servidor de eco do Python.

Uso: python testes/roda.py [caminho do cinza]   (da raiz do projeto, depois de cinza ext build)
Sem o caminho, usa o `cinza` do PATH. Sai com 1 se algum teste falhar.
"""
import http.server
import json
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CINZA = sys.argv[1] if len(sys.argv) > 1 else (shutil.which('cinza') or 'cinza')
falhas = 0


def confere(nome, ok, detalhe=''):
    global falhas
    print(('PASS  ' if ok else 'FAIL  ') + nome + ('' if ok else ': ' + detalhe), flush=True)
    if not ok:
        falhas += 1


def pede(metodo, url, corpo=None, cabecalhos=None):
    req = urllib.request.Request(url, data=corpo, method=metodo, headers=cabecalhos or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


# ── o servidor da Cinza ──────────────────────────────────────────────────────

def testa_servidor():
    porta_txt = RAIZ / 'testes' / 'porta.txt'
    porta_txt.unlink(missing_ok=True)
    pedidos = [
        ('hello', 'GET', '/hello?name=Ana', None, {}),
        ('hello sem nome', 'GET', '/hello', None, {}),
        ('echo json', 'POST', '/echo', json.dumps({'a': [1, 'ç']}).encode(), {'User-Agent': 'teste'}),
        ('broken', 'GET', '/broken', None, {}),
        ('bytes', 'GET', '/bytes', None, {}),
        ('404', 'GET', '/nada', None, {}),
        ('405', 'POST', '/hello', b'x', {}),
    ]
    proc = subprocess.Popen([CINZA, 'testes/servidor.cinza', str(len(pedidos))], cwd=RAIZ,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        # a primeira linha aparece antes de o servidor esperar (a saída num pipe: o print é esvaziado
        # antes de cada chamada à extensão)
        primeira = proc.stdout.readline().decode('utf-8', 'replace').strip()
        confere('servidor: a primeira linha aparece enquanto ele espera', primeira.startswith('ouvindo na porta'),
                repr(primeira))
        for _ in range(100):
            if porta_txt.exists() and porta_txt.read_text().strip():
                break
            time.sleep(0.1)
        base = f'http://127.0.0.1:{porta_txt.read_text().strip()}'
        st = pede('GET', base + '/static/leia.txt')   # o C++ serve sozinho: não conta nas requisições
        res = {nome: pede(m, base + c, corpo, cab) for nome, m, c, corpo, cab in pedidos}
        proc.wait(timeout=30)
        resto = proc.stdout.read().decode('utf-8', 'replace')
    finally:
        if proc.poll() is None:
            proc.kill()
    s, h, c = res['hello']
    confere('servidor: GET com parâmetro de consulta', s == 200 and c.decode() == 'hello, Ana', f'{s} {c!r}')
    s, h, c = res['hello sem nome']
    confere('servidor: o parâmetro que falta (else)', s == 200 and c.decode() == 'hello, world', f'{s} {c!r}')
    s, h, c = res['echo json']
    j = json.loads(c) if s == 201 else {}
    confere('servidor: POST com JSON, a resposta JSON e o cabeçalho',
            s == 201 and h.get('Content-Type') == 'application/json' and j.get('got') == {'a': [1, 'ç']} and
            j.get('method') == 'POST' and j.get('agent') == 'teste', f'{s} {h.get("Content-Type")} {c!r}')
    s, h, c = res['broken']
    confere('servidor: um erro dentro da rota é um 500, com o erro', s == 500 and b'IndexError' in c, f'{s} {c!r}')
    s, h, c = res['bytes']
    confere('servidor: bytes', s == 200 and c == bytes([0, 1, 254, 255]), f'{s} {c!r}')
    confere('servidor: 404 e 405', res['404'][0] == 404 and res['405'][0] == 405, f'{res["404"][0]} {res["405"][0]}')
    confere('servidor: os arquivos montados (mount), servidos pelo C++',
            st[0] == 200 and st[2].decode('utf-8').strip() == 'arquivo estático', f'{st[0]} {st[2]!r}')
    confere('servidor: termina depois das requisições pedidas', proc.returncode == 0 and 'fim' in resto,
            f'{proc.returncode} {resto!r} {proc.stderr.read().decode("utf-8", "replace")[-300:]!r}')


# ── o cliente da Cinza ───────────────────────────────────────────────────────

class Eco(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def responde(self, status, corpo, tipo='text/plain; charset=utf-8', extra=None):
        self.send_response(status)
        self.send_header('Content-Type', tipo)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path == '/texto':
            self.responde(200, 'olá, cliente'.encode(), extra={'X-Eco': 'sim'})
        elif self.path == '/binario':
            self.responde(200, bytes([0, 255, 128]), 'application/octet-stream')
        else:
            self.responde(404, b'nao achei')

    def corpo(self):
        return self.rfile.read(int(self.headers.get('Content-Length') or 0))

    def do_POST(self):
        c = self.corpo()
        self.responde(200, json.dumps({'metodo': 'POST', 'corpo': c.decode('utf-8'),
                                       'tipo': self.headers.get('Content-Type')}).encode(), 'application/json')

    def do_PUT(self):
        c = self.corpo()
        self.responde(200, json.dumps({'tamanho': len(c), 'x_teste': self.headers.get('X-Teste'),
                                       'bytes': list(c)}).encode(), 'application/json')


def testa_cliente():
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Eco)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        p = subprocess.run([CINZA, 'testes/cliente.cinza', f'http://127.0.0.1:{srv.server_address[1]}'], cwd=RAIZ,
                           capture_output=True, timeout=120)
    finally:
        srv.shutdown()
    saida = p.stdout.decode('utf-8', 'replace').replace('\r\n', '\n').splitlines()
    esperado = [
        'get: 200 true olá, cliente sim',
        'post_json: 200 POST {"nome":"Ana"} application/json',
        'put bytes: 200 3 sim',
        '404: 404 false',
        'require_ok: HTTP 404',
        'binario: [0, 255, 128]',
        'text de binario: core.Reply.text: o corpo não é texto UTF-8 (3 bytes): leia-o com bytes(), ou grave-o com save()',
        'rede: NetworkError',
        'https: https:// ainda não é suportado nesta versão do CinzaNet (só http://): \'https://exemplo.com/\'',
    ]
    for i, linha in enumerate(esperado):
        obtida = saida[i] if i < len(saida) else None
        confere('cliente: ' + linha.split(':')[0], obtida == linha, f'esperado {linha!r}, obtido {obtida!r}')
    confere('cliente: termina sem erro', p.returncode == 0,
            f'{p.returncode} {p.stderr.decode("utf-8", "replace")[-400:]!r}')


testa_servidor()
testa_cliente()
print(f'\n{"tudo certo" if falhas == 0 else str(falhas) + " falha(s)"}')
sys.exit(1 if falhas else 0)
