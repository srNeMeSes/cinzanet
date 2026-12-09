#!/usr/bin/env python3
"""Os testes do CinzaNet: o servidor da Cinza (testes/servidor.cinza) atendendo requisições do
Python, por HTTP e por HTTPS, e o cliente da Cinza (testes/cliente.cinza, testes/cliente_tls.cinza)
contra servidores de eco do Python. Os certificados de teste estão em testes/tls/.

Uso: python testes/roda.py [caminho do cinza]   (da raiz do projeto, depois de cinza ext build)
Sem o caminho, usa o `cinza` do PATH. Sai com 1 se algum teste falhar. Com CINZANET_INTERNET=1,
também um GET num site real por HTTPS (as autoridades do sistema).
"""
import http.server
import json
import os
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
CINZA = sys.argv[1] if len(sys.argv) > 1 else (shutil.which('cinza') or 'cinza')
TLS = RAIZ / 'testes' / 'tls'
CONFIA = ssl.create_default_context(cafile=str(TLS / 'ca.pem'))   # o lado do Python confia na autoridade de teste
falhas = 0


def confere(nome, ok, detalhe=''):
    global falhas
    print(('PASS  ' if ok else 'FAIL  ') + nome + ('' if ok else ': ' + detalhe), flush=True)
    if not ok:
        falhas += 1


def pede(metodo, url, corpo=None, cabecalhos=None):
    req = urllib.request.Request(url, data=corpo, method=metodo, headers=cabecalhos or {})
    try:
        with urllib.request.urlopen(req, timeout=15, context=CONFIA if url.startswith('https') else None) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


# ── o servidor da Cinza ──────────────────────────────────────────────────────

def testa_servidor(tls):
    modo = 'servidor https' if tls else 'servidor'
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
        ('param', 'GET', '/users/42', None, {}),
        ('fixo vence', 'GET', '/users/me', None, {}),
        ('dois params', 'GET', '/files/docs/a%20b.txt', None, {}),
        ('param vazio', 'GET', '/users/', None, {}),
        ('a mais', 'GET', '/users/42/x', None, {}),
        ('param 405', 'DELETE', '/users/42', None, {}),
        ('param errado', 'GET', '/wrong/1', None, {}),
        ('json inválido', 'POST', '/echo', b'{"a": 1,', {}),
        ('json não utf-8', 'POST', '/echo', b'\xff\xfe', {}),
        ('BadRequest', 'POST', '/users', b'{"age": 3}', {}),
        ('json válido', 'POST', '/users', '{"name": "Zé"}'.encode(), {}),
    ]
    proc = subprocess.Popen([CINZA, 'testes/servidor.cinza', str(len(pedidos))] + (['tls'] if tls else []), cwd=RAIZ,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        # a primeira linha aparece antes de o servidor esperar (a saída num pipe: o print é esvaziado
        # antes de cada chamada à extensão)
        primeira = proc.stdout.readline().decode('utf-8', 'replace').strip()
        confere(f'{modo}: a primeira linha aparece enquanto ele espera', primeira.startswith('ouvindo na porta'),
                repr(primeira))
        for _ in range(100):
            if porta_txt.exists() and porta_txt.read_text().strip():
                break
            time.sleep(0.1)
        base = f'{"https" if tls else "http"}://127.0.0.1:{porta_txt.read_text().strip()}'
        st = pede('GET', base + '/static/leia.txt')   # o C++ serve sozinho: não conta nas requisições
        res = {nome: pede(m, base + c, corpo, cab) for nome, m, c, corpo, cab in pedidos}
        proc.wait(timeout=30)
        resto = proc.stdout.read().decode('utf-8', 'replace')
    finally:
        if proc.poll() is None:
            proc.kill()
    s, h, c = res['hello']
    confere(f'{modo}: GET com parâmetro de consulta', s == 200 and c.decode() == 'hello, Ana', f'{s} {c!r}')
    s, h, c = res['hello sem nome']
    confere(f'{modo}: o parâmetro que falta (else)', s == 200 and c.decode() == 'hello, world', f'{s} {c!r}')
    s, h, c = res['echo json']
    j = json.loads(c) if s == 201 else {}
    confere(f'{modo}: POST com JSON, a resposta JSON e o cabeçalho',
            s == 201 and h.get('Content-Type') == 'application/json' and j.get('got') == {'a': [1, 'ç']} and
            j.get('method') == 'POST' and j.get('agent') == 'teste', f'{s} {h.get("Content-Type")} {c!r}')
    s, h, c = res['broken']
    confere(f'{modo}: um erro dentro da rota é um 500, com o erro', s == 500 and b'IndexError' in c, f'{s} {c!r}')
    s, h, c = res['bytes']
    confere(f'{modo}: bytes', s == 200 and c == bytes([0, 1, 254, 255]), f'{s} {c!r}')
    confere(f'{modo}: 404 e 405', res['404'][0] == 404 and res['405'][0] == 405, f'{res["404"][0]} {res["405"][0]}')
    s, h, c = res['param']
    confere(f'{modo}: o parâmetro do caminho (/users/:id)', s == 200 and c == b'user 42', f'{s} {c!r}')
    s, h, c = res['fixo vence']
    confere(f'{modo}: a rota fixa vence a com parâmetro (/users/me)', s == 200 and c == b'me (0 params)', f'{s} {c!r}')
    s, h, c = res['dois params']
    confere(f'{modo}: dois parâmetros, decodificados (%20)', s == 200 and c == b'docs|a b.txt', f'{s} {c!r}')
    confere(f'{modo}: um parâmetro vazio e um segmento a mais não casam',
            res['param vazio'][0] == 404 and res['a mais'][0] == 404, f'{res["param vazio"][0]} {res["a mais"][0]}')
    confere(f'{modo}: o caminho com parâmetro e outro método é um 405', res['param 405'][0] == 405,
            f'{res["param 405"][0]}')
    s, h, c = res['param errado']
    confere(f'{modo}: um parâmetro que a rota não tem é um KeyError (500)',
            s == 500 and c.decode() == "KeyError: no route parameter 'x' in the route /wrong/:id", f'{s} {c!r}')
    s, h, c = res['json inválido']
    confere(f'{modo}: um corpo que não é JSON é um 400, com o motivo',
            s == 400 and c.decode().startswith('the body is not JSON: Json.parse:'), f'{s} {c!r}')
    s, h, c = res['json não utf-8']
    confere(f'{modo}: um corpo que não é texto também é um 400',
            s == 400 and c == b'the body is not JSON: it is not UTF-8 text', f'{s} {c!r}')
    s, h, c = res['BadRequest']
    confere(f'{modo}: a rota recusa a entrada com http.BadRequest (400)',
            s == 400 and c == b"the field 'name' is required", f'{s} {c!r}')
    s, h, c = res['json válido']
    confere(f'{modo}: e aceita a entrada certa', s == 201 and c.decode() == 'created Zé', f'{s} {c!r}')
    confere(f'{modo}: os arquivos montados (mount), servidos pelo C++',
            st[0] == 200 and st[2].decode('utf-8').strip() == 'arquivo estático', f'{st[0]} {st[2]!r}')
    confere(f'{modo}: termina depois das requisições pedidas', proc.returncode == 0 and 'fim' in resto,
            f'{proc.returncode} {resto!r} {proc.stderr.read().decode("utf-8", "replace")[-300:]!r}')


# ── o cliente da Cinza ───────────────────────────────────────────────────────

class Eco(http.server.BaseHTTPRequestHandler):
    contagem = {}

    def log_message(self, *a):
        pass

    def conta(self):
        Eco.contagem[self.command] = Eco.contagem.get(self.command, 0) + 1

    def responde(self, status, corpo, tipo='text/plain; charset=utf-8', extra=None):
        self.send_response(status)
        self.send_header('Content-Type', tipo)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        if self.path == '/dados':
            self.responde(200, json.dumps({'accept': self.headers.get('Accept'), 'n': 7}).encode(), 'application/json')
        elif self.path == '/contagem':
            self.responde(200, json.dumps(Eco.contagem, sort_keys=True, separators=(',', ':')).encode(), 'application/json')
        elif self.path == '/texto':
            self.responde(200, 'olá, cliente'.encode(), extra={'X-Eco': 'sim'})
        elif self.path == '/binario':
            self.responde(200, bytes([0, 255, 128]), 'application/octet-stream')
        else:
            self.responde(404, b'nao achei')

    def corpo(self):
        return self.rfile.read(int(self.headers.get('Content-Length') or 0))

    def do_POST(self):
        self.conta()
        c = self.corpo()
        self.responde(200, json.dumps({'metodo': 'POST', 'corpo': c.decode('utf-8'),
                                       'tipo': self.headers.get('Content-Type')}).encode(), 'application/json')

    def do_PATCH(self):
        c = self.corpo()
        self.responde(200, json.dumps({'metodo': 'PATCH', 'corpo': c.decode('utf-8'),
                                       'tipo': self.headers.get('Content-Type')}).encode(), 'application/json')

    def do_PUT(self):
        self.conta()
        c = self.corpo()
        self.responde(200, json.dumps({'tamanho': len(c), 'x_teste': self.headers.get('X-Teste'),
                                       'bytes': list(c)}).encode(), 'application/json')


def testa_cliente():
    Eco.contagem = {}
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
        'text de binario: core.Reply.text: the body is not UTF-8 text (3 bytes): read it with bytes(), or write it to a file with save()',
        'rede: NetworkError',
        'url: the URL must start with http:// or https://: \'ftp://exemplo.com/\'',
        'uma requisição por envio: {"POST":1,"PUT":1}',
        "rota sem barra: ValueError the path of a route starts with '/': 'users'",
        "parâmetro sem nome: ValueError a route parameter needs a name (':id'): '/a/:'",
        "parâmetro repetido: ValueError the route parameter 'x' appears twice: '/a/:x/b/:x'",
        'rota repetida: ValueError the route GET /users/:name was already added (as /users/:id)',
        'outro método: aceito',
        'get_json: application/json 7',
        'get_json 404: HTTP 404',
        'put_json: 200 10',
        'patch_json: 200 PATCH {"x":true} application/json',
    ]
    for i, linha in enumerate(esperado):
        obtida = saida[i] if i < len(saida) else None
        confere('cliente: ' + linha.split(':')[0], obtida == linha, f'esperado {linha!r}, obtido {obtida!r}')
    confere('cliente: termina sem erro', p.returncode == 0,
            f'{p.returncode} {p.stderr.decode("utf-8", "replace")[-400:]!r}')


def servidor_tls(certificado):
    """Um servidor de eco do Python por HTTPS, com um dos certificados de teste"""
    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Eco)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(TLS / f'{certificado}.pem'), str(TLS / f'{certificado}.key'))
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    srv.handle_error = lambda *a: None   # o cliente que recusa o certificado corta a conexão: o esperado
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def testa_cliente_tls():
    seguro, outro = servidor_tls('servidor'), servidor_tls('outro')
    simples = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Eco)
    threading.Thread(target=simples.serve_forever, daemon=True).start()
    try:
        p = subprocess.run([CINZA, 'testes/cliente_tls.cinza', f'https://127.0.0.1:{seguro.server_address[1]}',
                            f'https://127.0.0.1:{outro.server_address[1]}', f'http://127.0.0.1:{simples.server_address[1]}',
                            f'https://127.0.0.1:{simples.server_address[1]}'],
                           cwd=RAIZ, capture_output=True, timeout=120)
    finally:
        for s in (seguro, outro, simples):
            s.shutdown()
    saida = p.stdout.decode('utf-8', 'replace').replace('\r\n', '\n').splitlines()
    # (o começo da linha, o que ela precisa conter)
    esperado = [
        ('https: 200 olá, cliente sim', ''),
        ('post https: olá por TLS', ''),
        ('sem ca_file: core.NetworkError', "the server's certificate was not accepted"),
        ('nome errado: core.NetworkError', "the server's certificate is not for this host name"),
        ('ca em http: ExtensionError', 'ca_file() is only for https://'),
        ('ca inexistente: ExtensionError', "could not read the authority (ca_file) 'testes/tls/nao_existe.pem'"),
        ('ca que não é certificado: ExtensionError',
         "'testes/tls/servidor.key' is not the authority (ca_file) in PEM format (-----BEGIN CERTIFICATE-----)"),
        ('https numa porta http: core.NetworkError', 'the secure connection (TLS) failed'),
        ('tls sem arquivo:', "could not read the certificate 'testes/tls/nao_existe.pem'"),
        ('tls com a chave de outro:', "the certificate 'testes/tls/servidor.pem' and the key 'testes/tls/outro.key' do not work together"),
        ('tls depois do start:', 'tls() comes before start()'),
        ('mount depois do start:', 'mount() comes before start()'),
    ]
    for i, (comeco, contem) in enumerate(esperado):
        obtida = saida[i] if i < len(saida) else ''
        confere('cliente https: ' + comeco.split(':')[0], obtida.startswith(comeco) and contem in obtida,
                f'esperado {comeco!r} com {contem!r}, obtido {obtida!r}')
    confere('cliente https: termina sem erro', p.returncode == 0 and len(saida) == len(esperado),
            f'{p.returncode} {saida[len(esperado):]!r} {p.stderr.decode("utf-8", "replace")[-400:]!r}')


def testa_internet():
    """As autoridades do sistema (no Windows, as do Windows): um site real, por HTTPS"""
    p = subprocess.run([CINZA, 'testes/internet.cinza'], cwd=RAIZ, capture_output=True, timeout=120)
    saida = p.stdout.decode('utf-8', 'replace').strip()
    confere('internet: um site real por HTTPS, pelas autoridades do sistema', p.returncode == 0 and saida == '200',
            f'{p.returncode} {saida!r} {p.stderr.decode("utf-8", "replace")[-400:]!r}')


testa_servidor(False)
testa_servidor(True)
testa_cliente()
testa_cliente_tls()
if os.environ.get('CINZANET_INTERNET') == '1':
    testa_internet()
print(f'\n{"tudo certo" if falhas == 0 else str(falhas) + " falha(s)"}')
sys.exit(1 if falhas else 0)
