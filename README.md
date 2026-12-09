# CinzaNet

HTTP para a [linguagem Cinza](https://github.com/srNeMeSes/Cinza_Language): um cliente para consumir
APIs e um servidor para escrever serviços, direto em Cinza.

```cinza
import cinzanet.http;

fn main() {
  http.Response r = http.get("https://api.exemplo.com/usuarios/1");
  print(r.status(), r.json().field("nome").as_text());
}
```

O CinzaNet é uma **extensão em C++** da Cinza (o núcleo, sobre o
[cpp-httplib](https://github.com/yhirose/cpp-httplib)) com uma **camada em Cinza** por cima — a API que
os programas usam, com as garantias da linguagem. É também um exemplo de como escrever uma
biblioteca nativa para a Cinza (o capítulo 28 do livro da Cinza explica o desenho).

> **Versão 0.3 (prévia).** `http://` e `https://`, no cliente e no servidor; rotas com parâmetros
> no caminho (`/usuarios/:id`); JSON nos dois lados. A API pode mudar até a 1.0.

## Instalar

No `czm.mod` do seu projeto (a palavra `nativo` aceita o código C++ do pacote):

```text
requer github.com/srNeMeSes/cinzanet v0.3.0 nativo
```

ou `cinza add github.com/srNeMeSes/cinzanet v0.3.0 --nativo`. O `cinza get` baixa o pacote da sua
plataforma (Windows x64 ou Linux x86-64); sem ele, compila a fonte com o compilador de C++ do sistema.

O HTTPS é o do [OpenSSL 3](https://www.openssl.org/). No **Windows**, ele vai dentro da DLL do pacote
(nada a instalar). No **Linux**, o pacote usa o `libssl.so.3` do sistema, que recebe as atualizações
de segurança da distribuição: ele já vem no Ubuntu 22.04, no Debian 12, no Fedora, no RHEL 9 e nos
mais novos.

## O cliente

```cinza
import Files;
import Json;
import cinzanet.core;
import cinzanet.http;

fn main() {
  // os atalhos
  http.Response r = http.get("http://localhost:8080/texto");
  print(r.status(), r.ok(), r.text(), r.header("content-type") else "-");

  Json.Value novo = Json.new_object();
  novo.set("nome", Json.from_text("Ana"));
  http.Response criado = http.post_json("http://localhost:8080/usuarios", novo);
  criado.require_ok();                    // HttpError num status que não é 2xx

  // a requisição completa
  http.Request p = new http.Request("PUT", "http://localhost:8080/foto");
  p.header("Authorization", "Bearer abc");
  p.body_bytes(Files.read_bytes("foto.png"));
  p.timeout(5000);                        // em milissegundos (padrão: 30 s)
  http.Response resp = p.send();

  try {
    http.get("http://nao-existe.invalid/");
  } except (core.NetworkError e) {        // o nome, a conexão, o tempo: uma falha de rede
    print("falhou:", e.message);
  }
}
```

- **JSON:** `http.get_json(url)` pede JSON (`Accept: application/json`), exige um 2xx (senão
  `HttpError`) e devolve o `Json.Value`; `post_json`, `put_json` e `patch_json` enviam um valor
  (`Content-Type: application/json`) e devolvem a resposta.
- Um **404 ou um 500 não lança erro**: é uma resposta como as outras. `require_ok()` a transforma em
  `HttpError` quando o programa só segue com um 2xx.
- O corpo da resposta fica no C++ até ser pedido: `text()` (UTF-8; um corpo binário lança erro, que
  aponta o `bytes()`), `bytes()` (uma `list<i32>` de 0 a 255), `json()` ou `save(caminho)`, que grava
  direto no disco — o jeito certo para um arquivo grande.

### HTTPS no cliente

Uma URL `https://` funciona como uma `http://`. O certificado do servidor é **sempre conferido**: ele
precisa ser de uma autoridade em que o sistema confia (no Windows, as do próprio Windows; no Linux, as
da distribuição), estar no prazo e ser para o nome da URL. Um certificado recusado é um
`core.NetworkError`, que diz o motivo.

Para um servidor com uma autoridade própria (uma rede interna, um servidor de testes), `ca_file`
troca as autoridades do sistema pelas de um arquivo PEM:

```cinza
http.Request r = new http.Request("GET", "https://interno.empresa:8443/status");
r.ca_file("certs/autoridade-interna.pem");
http.Response resp = r.send();
```

Não há como desligar a conferência: um certificado que não confere é um erro, não um aviso.

## O servidor

```cinza
import cinzanet.http;

class Hello : http.Route {
  pub {
    Hello() {}

    fn handle(http.ServerRequest req) -> http.Response {
      return http.text(200, "olá, " + (req.query("nome") else "mundo"));
    }
  }
}

fn main() {
  http.Router rotas = new http.Router();
  rotas.add("GET", "/hello", new Hello());
  http.Server servidor = new http.Server("0.0.0.0", 8080);
  servidor.mount("/static", "publico");   // arquivos servidos pelo C++, sem passar pelo programa
  print("ouvindo na porta", servidor.port());
  servidor.serve(rotas);
}
```

- Uma **rota** é um objeto que cumpre a interface `http.Route` (a Cinza não tem funções como valor:
  o roteador chama o `handle` do objeto). O `Router` acha a rota pelo método e pelo caminho: sem
  ela, 404; com o caminho e outro método, 405; **um erro dentro de uma rota é um 500**, com o erro no
  corpo, e o servidor continua.
- **Parâmetros no caminho:** um trecho que começa com `:` casa com qualquer trecho não vazio, e a
  rota o lê com `req.param(nome)` (já decodificado: `%20` vira espaço). Quando mais de uma rota casa,
  vence a com mais trechos fixos, seja qual for a ordem do `add`:

  ```cinza
  rotas.add("GET", "/usuarios/:id", new Usuario());   // /usuarios/42 → req.param("id") == "42"
  rotas.add("GET", "/usuarios/eu", new Eu());         // /usuarios/eu vem para esta
  ```

  `req.param` de um nome que a rota não tem é um `KeyError`; `req.params()` dá todos. O `add` recusa
  (`ValueError`) um caminho sem `/` no começo, um parâmetro sem nome ou repetido e uma rota
  repetida (o mesmo método e o mesmo caminho, mesmo com outros nomes de parâmetro).
- As respostas: `http.text(status, texto)`, `http.json(status, valor)`, `http.bytes(status, bytes,
  tipo)` e `http.file(status, caminho, tipo)`; `set_header(nome, valor)` acrescenta um cabeçalho.
- Na requisição: `method()`, `path()`, `query(nome)`, `header(nome)` (sem distinguir maiúsculas),
  `text()`, `bytes()` e `json()`.
- **A entrada errada é um 400:** `req.json()` de um corpo que não é JSON lança `http.BadRequest`, e
  a rota pode lançá-lo também, para recusar o que o cliente mandou; o `Router` o responde com um 400
  e a mensagem no corpo (os outros erros continuam sendo um 500):

  ```cinza
  fn handle(http.ServerRequest req) -> http.Response {
    Json.Value v = req.json();                      // corpo inválido: 400
    if (Json.Value nome = v.get("nome")) {
      return http.text(201, "criado: " + nome.as_text());
    }
    throw http.BadRequest("o campo 'nome' é obrigatório");
  }
  ```
- **Conduzir o próprio laço:** em vez do `serve`, `servidor.next(espera_ms)` devolve a próxima
  requisição (ou `null` quando o tempo acaba), e `req.respond(resposta)` a responde.

### HTTPS no servidor

`tls(certificado, chave)`, antes de começar a servir: os dois arquivos em PEM (o certificado com a
cadeia, se houver, e a chave dele, sem senha). O resto do servidor não muda.

```cinza
http.Server servidor = new http.Server("0.0.0.0", 8443);
servidor.tls("certs/servidor.pem", "certs/servidor.key");
servidor.serve(rotas);
```

O `tls` e o `mount` vêm antes do `start()` (ou do primeiro `next`/`serve`, que o chamam).

**Como funciona por dentro, e o limite.** As threads do C++ aceitam as conexões e leem as
requisições; o programa Cinza as atende **uma por vez** (a Cinza não tem concorrência), e uma rota
lenta segura as outras. Os arquivos montados (`mount`) não passam pelo programa: o C++ os serve em
paralelo. Uma requisição sem resposta em 120 s recebe um 504.

## Desenvolver

```console
$ cinza ext build                       # compila o núcleo em nativo/
$ python testes/roda.py                 # os testes: o servidor e o cliente, por HTTP e HTTPS
$ cinza ext build --empacotar v0.3.0    # o pacote do release, em dist/
```

Para compilar, o OpenSSL 3 de desenvolvimento: no Windows, o GCC do MSYS2 UCRT64 com o pacote
`mingw-w64-ucrt-x86_64-openssl` (`CINZA_CXX` apontando para o `g++` dele, e a pasta `ucrt64/bin` no
`PATH`); no Linux, o `libssl-dev` (Debian, Ubuntu) ou o `openssl-devel` (Fedora, RHEL). Com
`CINZANET_INTERNET=1`, o `roda.py` também faz um GET num site real por HTTPS.

O `cpp/opcoes.txt` é a receita do compilador (os sockets e o OpenSSL de cada sistema). O cpp-httplib
vai em `cpp/httplib/`, na versão de `cpp/httplib/VERSAO`. Os certificados dos testes estão em
`testes/tls/` (feitos pelo `gera.sh` de lá; só para os testes).

## Licença

MIT ([LICENSE](LICENSE)). O cpp-httplib também é MIT ([cpp/httplib/LICENSE](cpp/httplib/LICENSE)). O
OpenSSL é Apache 2.0 ([cpp/openssl/LICENSE](cpp/openssl/LICENSE)); no Windows ele vai dentro da DLL, e
a licença dele vai no pacote (`OPENSSL-LICENSE.txt`).
