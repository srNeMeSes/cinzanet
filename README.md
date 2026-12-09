# CinzaNet

HTTP para a [linguagem Cinza](https://github.com/srNeMeSes/Cinza_Language): um cliente para consumir
APIs e um servidor para escrever serviços, direto em Cinza.

```cinza
import cinzanet.http;

fn main() {
  http.Response r = http.get("http://api.exemplo.com/usuarios/1");
  print(r.status(), r.json().field("nome").as_text());
}
```

O CinzaNet é uma **extensão em C++** da Cinza (o núcleo, sobre o
[cpp-httplib](https://github.com/yhirose/cpp-httplib)) com uma **camada em Cinza** por cima — a API que
os programas usam, com as garantias da linguagem. É também um exemplo de como escrever uma
biblioteca nativa para a Cinza (o capítulo 28 do livro da Cinza explica o desenho).

> **Versão 0.1 (prévia).** Só `http://` por enquanto; o `https://` vem na próxima versão. A API pode
> mudar até a 1.0.

## Instalar

No `czm.mod` do seu projeto (a palavra `nativo` aceita o código C++ do pacote):

```text
requer github.com/srNeMeSes/cinzanet v0.1.0 nativo
```

ou `cinza add github.com/srNeMeSes/cinzanet v0.1.0 --nativo`. O `cinza get` baixa o pacote da sua
plataforma (Windows x64 ou Linux x86-64); sem ele, compila a fonte com o compilador de C++ do sistema.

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

- Um **404 ou um 500 não lança erro**: é uma resposta como as outras. `require_ok()` a transforma em
  `HttpError` quando o programa só segue com um 2xx.
- O corpo da resposta fica no C++ até ser pedido: `text()` (UTF-8; um corpo binário lança erro, que
  aponta o `bytes()`), `bytes()` (uma `list<i32>` de 0 a 255), `json()` ou `save(caminho)`, que grava
  direto no disco — o jeito certo para um arquivo grande.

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
- As respostas: `http.text(status, texto)`, `http.json(status, valor)`, `http.bytes(status, bytes,
  tipo)` e `http.file(status, caminho, tipo)`; `set_header(nome, valor)` acrescenta um cabeçalho.
- Na requisição: `method()`, `path()`, `query(nome)`, `header(nome)` (sem distinguir maiúsculas),
  `text()`, `bytes()` e `json()`.
- **Conduzir o próprio laço:** em vez do `serve`, `servidor.next(espera_ms)` devolve a próxima
  requisição (ou `null` quando o tempo acaba), e `req.respond(resposta)` a responde.

**Como funciona por dentro, e o limite.** As threads do C++ aceitam as conexões e leem as
requisições; o programa Cinza as atende **uma por vez** (a Cinza não tem concorrência), e uma rota
lenta segura as outras. Os arquivos montados (`mount`) não passam pelo programa: o C++ os serve em
paralelo. Uma requisição sem resposta em 120 s recebe um 504.

## Desenvolver

```console
$ cinza ext build                       # compila o núcleo em nativo/
$ python testes/roda.py                 # os testes: o servidor e o cliente, contra o Python
$ cinza ext build --empacotar v0.1.0    # o pacote do release, em dist/
```

O `cpp/opcoes.txt` é a receita do compilador (no Windows, os sockets: `-lws2_32`). O cpp-httplib vai
em `cpp/httplib/`, na versão de `cpp/httplib/VERSAO`.

## Licença

MIT ([LICENSE](LICENSE)). O cpp-httplib também é MIT ([cpp/httplib/LICENSE](cpp/httplib/LICENSE)).
