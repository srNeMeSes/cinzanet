// O núcleo do CinzaNet, sobre o cpp-httplib (cpp/httplib/httplib.h, licença MIT): o cliente HTTP e
// o servidor. O contrato está em core.cinza; a API que os programas usam, em http.cinza.
//
// As regras da ABI da Cinza que moldam este arquivo (extensoes/DESENHO.md 4.3 e 4.8):
// - só a thread da chamada fala com o host: as threads do servidor (as do cpp-httplib) nunca tocam
//   num valor da Cinza — elas só põem cada requisição numa fila e esperam a resposta;
// - a extensão não chama a Cinza: o programa conduz o laço, pegando a próxima requisição com
//   Server.next() e respondendo com Incoming.respond_*();
// - os corpos ficam no C++ (um std::string) até o programa pedi-los.
//
// O HTTPS é o do cpp-httplib sobre o OpenSSL 3 (no Windows, estático dentro da DLL; no Linux, o
// libssl.so.3 do sistema, que recebe as atualizações de segurança da distribuição). O cliente
// confere o certificado do servidor pelas autoridades do sistema (no Windows, as do próprio Windows);
// ca_file troca as do sistema pelas de um arquivo.
#define CPPHTTPLIB_OPENSSL_SUPPORT
#include "httplib/httplib.h"

#include <cinza/extensao.hpp>

#include <chrono>
#include <condition_variable>
#include <deque>
#include <filesystem>
#include <fstream>
#include <future>
#include <iterator>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <string>
#include <thread>
#include <vector>

namespace {

using Cabecalhos = std::map<std::string, std::string>;

// ── o que vale para o cliente e para o servidor ─────────────────────────────

bool utf8Valido(const std::string& s) {
    std::size_t i = 0;
    while (i < s.size()) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        const std::size_t n = c < 0x80 ? 1 : (c >> 5) == 0x6 ? 2 : (c >> 4) == 0xE ? 3 : (c >> 3) == 0x1E ? 4 : 0;
        if (n == 0 || i + n > s.size()) return false;
        for (std::size_t k = 1; k < n; ++k)
            if ((static_cast<unsigned char>(s[i + k]) & 0xC0) != 0x80) return false;
        if (n == 2 && c < 0xC2) return false;   // forma longa demais
        if (n == 3) {
            const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
            if ((c == 0xE0 && c1 < 0xA0) || (c == 0xED && c1 >= 0xA0)) return false;   // longa / substituto
        }
        if (n == 4) {
            const unsigned char c1 = static_cast<unsigned char>(s[i + 1]);
            if ((c == 0xF0 && c1 < 0x90) || c > 0xF4 || (c == 0xF4 && c1 >= 0x90)) return false;
        }
        i += n;
    }
    return true;
}

// o corpo como texto da Cinza: UTF-8 válido, ou o erro que diz o que fazer
std::string comoTexto(const std::string& corpo) {
    if (!utf8Valido(corpo))
        throw cz::Erro("o corpo não é texto UTF-8 (" + std::to_string(corpo.size()) +
                       " bytes): leia-o com bytes(), ou grave-o com save()");
    return corpo;
}

// Um caminho da Cinza (UTF-8) como o sistema o abre: no Windows, um caminho estreito é lido na página
// de código ANSI, e um nome com acento não abriria
std::filesystem::path caminhoDe(const std::string& s) {
    return std::filesystem::u8path(s);
}

std::string leArquivo(const std::string& caminho, const std::string& oQue) {
    std::ifstream f(caminhoDe(caminho), std::ios::binary);
    if (!f) throw cz::Erro("não foi possível ler " + oQue + " '" + caminho + "'");
    return std::string((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}

// um arquivo PEM com o bloco pedido (CERTIFICATE, PRIVATE KEY...): o erro diz qual arquivo não é
std::string lePem(const std::string& caminho, const std::string& oQue, const char* bloco) {
    std::string pem = leArquivo(caminho, oQue);
    if (pem.find(std::string("-----BEGIN ") + bloco) == std::string::npos &&
        !(std::string(bloco) == "PRIVATE KEY" && pem.find("PRIVATE KEY-----") != std::string::npos))
        throw cz::Erro("'" + caminho + "' não é " + oQue + " no formato PEM (-----BEGIN " + bloco + "-----)");
    return pem;
}

std::vector<std::uint8_t> comoBytes(const std::string& corpo) {
    return std::vector<std::uint8_t>(corpo.begin(), corpo.end());
}

void grava(const std::string& corpo, const std::string& caminho) {
    std::ofstream f(caminhoDe(caminho), std::ios::binary);
    f.write(corpo.data(), static_cast<std::streamsize>(corpo.size()));
    if (!f) throw cz::Erro("não foi possível gravar '" + caminho + "'");
}

// o nome de um cabeçalho não distingue maiúsculas (content-type, Content-Type)
bool ehContentType(const std::string& nome) {
    static const char alvo[] = "content-type";
    if (nome.size() != sizeof alvo - 1) return false;
    for (std::size_t i = 0; i < nome.size(); ++i) {
        char c = nome[i];
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
        if (c != alvo[i]) return false;
    }
    return true;
}

// os cabeçalhos: um nome que aparece mais de uma vez (Set-Cookie) fica com os valores juntos, por
// ", " — o dict da Cinza tem uma entrada por chave
Cabecalhos juntaCabecalhos(const httplib::Headers& hs) {
    Cabecalhos r;
    for (const auto& [k, v] : hs) {
        auto it = r.find(k);
        if (it == r.end()) r.emplace(k, v);
        else it->second += ", " + v;
    }
    return r;
}

// ── o cliente ────────────────────────────────────────────────────────────────

class Reply {
public:
    Reply(int status, Cabecalhos cabecalhos, std::string corpo)
        : status_(status), cabecalhos_(std::move(cabecalhos)), corpo_(std::move(corpo)) {}
    int32_t status() const { return status_; }
    Cabecalhos headers() const { return cabecalhos_; }
    int64_t size() const { return static_cast<int64_t>(corpo_.size()); }
    std::string text() const { return comoTexto(corpo_); }
    std::vector<std::uint8_t> bytes() const { return comoBytes(corpo_); }
    void save(const std::string& caminho) const { grava(corpo_, caminho); }

private:
    int         status_;
    Cabecalhos  cabecalhos_;
    std::string corpo_;
};

// "https://host:porta/caminho?consulta" → a base ("https://host:porta") e o resto ("/caminho?consulta")
struct Url {
    std::string base, caminho;
    bool        segura = false;
};

Url separaUrl(const std::string& url) {
    std::size_t inicio = 0;
    Url u;
    if (url.rfind("https://", 0) == 0) {
        inicio = 8;
        u.segura = true;
    } else if (url.rfind("http://", 0) == 0) {
        inicio = 7;
    } else {
        throw cz::Erro("NetworkError", "a URL precisa começar com http:// ou https://: '" + url + "'");
    }
    const std::size_t barra = url.find('/', inicio);
    u.base = barra == std::string::npos ? url : url.substr(0, barra);
    u.caminho = barra == std::string::npos ? "/" : url.substr(barra);
    return u;
}

// O que falhou, em português; nas falhas do certificado, o motivo que o OpenSSL deu (expirado,
// autoassinado...) e o que fazer
std::string descreveFalha(const httplib::Result& r, bool comAutoridade) {
    const auto e = r.error();
    if (e == httplib::Error::SSLServerVerification) {
        std::string s = "o certificado do servidor não foi aceito";
        const long codigo = static_cast<long>(r.ssl_backend_error());
        if (codigo > 0 && codigo < 1000) s += std::string(" (") + X509_verify_cert_error_string(codigo) + ")";
        s += comAutoridade ? ": ele não é da autoridade de ca_file()"
                           : ": ele não é de uma autoridade em que o sistema confia (para uma autoridade "
                             "própria, use ca_file())";
        return s;
    }
    if (e == httplib::Error::SSLServerHostnameVerification)
        return "o certificado do servidor não é para este nome";
    if (e == httplib::Error::SSLConnection)
        return "a conexão segura (TLS) falhou — o servidor fala HTTPS nesta porta?";
    return httplib::to_string(e);
}

std::unique_ptr<Reply> envia(const std::string& metodo, const std::string& url, const Cabecalhos& cabecalhos,
                             const std::string* corpo, const std::string& autoridade, int32_t tempo_ms) {
    const Url u = separaUrl(url);
    const std::string& caminho = u.caminho;
    httplib::Client cli(u.base);
    if (!autoridade.empty()) {
        if (!u.segura) throw cz::Erro("ca_file() vale só para https://: '" + url + "'");
        // as autoridades do arquivo no lugar das do sistema (o Windows não confere mais a cadeia)
        const std::string pem = lePem(autoridade, "a autoridade (ca_file)", "CERTIFICATE");
        cli.load_ca_cert_store(pem.data(), pem.size());
    }
    const auto tempo = std::chrono::milliseconds(tempo_ms > 0 ? tempo_ms : 30000);
    cli.set_connection_timeout(tempo);
    cli.set_read_timeout(tempo);
    cli.set_write_timeout(tempo);
    httplib::Headers hs;
    std::string tipo = "application/octet-stream";
    for (const auto& [k, v] : cabecalhos) {
        if (ehContentType(k)) tipo = v;
        else hs.emplace(k, v);
    }
    const std::string vazio;
    const std::string& c = corpo ? *corpo : vazio;
    httplib::Result r;
    if (metodo == "GET") r = cli.Get(caminho, hs);
    else if (metodo == "HEAD") r = cli.Head(caminho, hs);
    else if (metodo == "OPTIONS") r = cli.Options(caminho, hs);
    else if (metodo == "DELETE") r = corpo ? cli.Delete(caminho, hs, c, tipo) : cli.Delete(caminho, hs);
    else if (metodo == "POST") r = cli.Post(caminho, hs, c, tipo);
    else if (metodo == "PUT") r = cli.Put(caminho, hs, c, tipo);
    else if (metodo == "PATCH") r = cli.Patch(caminho, hs, c, tipo);
    else throw cz::Erro("método HTTP desconhecido: '" + metodo + "' (GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS)");
    if (!r) throw cz::Erro("NetworkError", metodo + " " + url + ": " + descreveFalha(r, !autoridade.empty()));
    return std::make_unique<Reply>(r->status, juntaCabecalhos(r->headers), std::move(r->body));
}

std::unique_ptr<Reply> request(const std::string& metodo, const std::string& url, const Cabecalhos& cabecalhos,
                               const std::string& autoridade, int32_t tempo_ms) {
    return envia(metodo, url, cabecalhos, nullptr, autoridade, tempo_ms);
}
std::unique_ptr<Reply> requestText(const std::string& metodo, const std::string& url, const Cabecalhos& cabecalhos,
                                   const std::string& corpo, const std::string& autoridade, int32_t tempo_ms) {
    return envia(metodo, url, cabecalhos, &corpo, autoridade, tempo_ms);
}
std::unique_ptr<Reply> requestBytes(const std::string& metodo, const std::string& url, const Cabecalhos& cabecalhos,
                                    const std::vector<std::uint8_t>& corpo, const std::string& autoridade,
                                    int32_t tempo_ms) {
    const std::string c(corpo.begin(), corpo.end());
    return envia(metodo, url, cabecalhos, &c, autoridade, tempo_ms);
}

// ── o servidor ───────────────────────────────────────────────────────────────

// A resposta que o programa deu (ou a que o servidor dá sozinho, se ele não der)
struct Saida {
    int         status = 500;
    Cabecalhos  cabecalhos;
    std::string corpo;
    std::string tipo = "text/plain; charset=utf-8";
};

// Uma requisição na fila: os dados (copiados da thread do cpp-httplib) e a promessa da resposta
struct Pendente {
    std::string         metodo, caminho, corpo;
    Cabecalhos          consulta, cabecalhos;
    std::promise<Saida> resposta;
    bool                respondida = false;
};

class Incoming {
public:
    explicit Incoming(std::shared_ptr<Pendente> p) : p_(std::move(p)) {}
    // sem resposta (o programa esqueceu, ou um erro a interrompeu): um 500, para o cliente não esperar
    ~Incoming() {
        if (!p_->respondida) {
            Saida s;
            s.status = 500;
            s.corpo = "a rota não respondeu";
            p_->respondida = true;
            p_->resposta.set_value(std::move(s));
        }
    }
    std::string method() const { return p_->metodo; }
    std::string path() const { return p_->caminho; }
    Cabecalhos query() const { return p_->consulta; }
    Cabecalhos headers() const { return p_->cabecalhos; }
    int64_t size() const { return static_cast<int64_t>(p_->corpo.size()); }
    std::string text() const { return comoTexto(p_->corpo); }
    std::vector<std::uint8_t> bytes() const { return comoBytes(p_->corpo); }

    void respondText(int32_t status, const Cabecalhos& cabecalhos, const std::string& corpo) {
        responde(status, cabecalhos, corpo, "text/plain; charset=utf-8");
    }
    void respondBytes(int32_t status, const Cabecalhos& cabecalhos, const std::vector<std::uint8_t>& corpo) {
        responde(status, cabecalhos, std::string(corpo.begin(), corpo.end()), "application/octet-stream");
    }
    void respondFile(int32_t status, const Cabecalhos& cabecalhos, const std::string& caminho) {
        responde(status, cabecalhos, leArquivo(caminho, "o arquivo"), "application/octet-stream");
    }

private:
    void responde(int32_t status, const Cabecalhos& cabecalhos, std::string corpo, const char* tipo_padrao) {
        if (p_->respondida) throw cz::Erro("esta requisição já foi respondida");
        if (status < 100 || status > 599) throw cz::Erro("status HTTP inválido: " + std::to_string(status));
        Saida s;
        s.status = status;
        s.corpo = std::move(corpo);
        s.tipo = tipo_padrao;
        for (const auto& [k, v] : cabecalhos) {
            if (ehContentType(k)) s.tipo = v;
            else s.cabecalhos.emplace(k, v);
        }
        p_->respondida = true;
        p_->resposta.set_value(std::move(s));
    }

    std::shared_ptr<Pendente> p_;
};

class Server {
public:
    Server(const std::string& host, int32_t porta) : host_(host), porta_(porta) {
        if (porta < 0 || porta > 65535) throw cz::Erro("porta inválida: " + std::to_string(porta));
    }
    ~Server() { stop(); }

    // HTTPS: o certificado (com a cadeia, se houver) e a chave dele, em PEM
    void tls(const std::string& certificado, const std::string& chave) {
        if (srv_) throw cz::Erro("tls() vem antes de start()");
        cert_ = lePem(certificado, "o certificado", "CERTIFICATE");
        chave_ = lePem(chave, "a chave", "PRIVATE KEY");
        nomeCert_ = certificado;
        nomeChave_ = chave;
    }

    void start() {
        if (srv_) throw cz::Erro("o servidor já foi iniciado");
        std::unique_ptr<httplib::Server> srv;
        if (cert_.empty()) {
            srv = std::make_unique<httplib::Server>();
        } else {
            httplib::SSLServer::PemMemory pem{cert_.data(), cert_.size(), chave_.data(), chave_.size(),
                                              nullptr,      0,            nullptr};
            auto s = std::make_unique<httplib::SSLServer>(pem);
            if (!s->is_valid())
                throw cz::Erro("o certificado '" + nomeCert_ + "' e a chave '" + nomeChave_ +
                               "' não servem juntos (a chave é a deste certificado? ela está protegida por senha?)");
            srv = std::move(s);
        }
        // toda requisição (de qualquer método e caminho) vai para a fila; as dos prefixos montados
        // (mount) o cpp-httplib serve sozinho, sem passar pelo programa
        auto entra = [this](const httplib::Request& req, httplib::Response& res) { atende(req, res); };
        srv->Get(".*", entra);
        srv->Post(".*", entra);
        srv->Put(".*", entra);
        srv->Patch(".*", entra);
        srv->Delete(".*", entra);
        srv->Options(".*", entra);
        for (const auto& [prefixo, pasta] : montagens_)
            if (!srv->set_mount_point(prefixo, pasta))
                throw cz::Erro("a pasta '" + pasta + "' não existe (mount '" + prefixo + "')");
        const int p = porta_ == 0 ? srv->bind_to_any_port(host_) : (srv->bind_to_port(host_, porta_) ? porta_ : -1);
        if (p < 0)
            throw cz::Erro("NetworkError", "não foi possível ouvir em " + host_ + ":" + std::to_string(porta_) +
                                               " (a porta está ocupada, ou o endereço não é desta máquina?)");
        porta_ = p;
        srv_ = std::move(srv);
        thread_ = std::thread([this] { srv_->listen_after_bind(); });
    }
    int32_t port() const { return porta_; }
    void mount(const std::string& prefixo, const std::string& pasta) {
        if (srv_) throw cz::Erro("mount() vem antes de start()");
        std::error_code ec;
        if (!std::filesystem::is_directory(caminhoDe(pasta), ec))
            throw cz::Erro("a pasta '" + pasta + "' não existe (mount '" + prefixo + "')");
        montagens_.emplace_back(prefixo, pasta);
    }

    std::optional<std::unique_ptr<Incoming>> next(int32_t espera_ms) {
        std::unique_lock<std::mutex> trava(m_);
        const auto ate = std::chrono::steady_clock::now() + std::chrono::milliseconds(espera_ms > 0 ? espera_ms : 0);
        if (!tem_.wait_until(trava, ate, [this] { return !fila_.empty() || parado_; }) || fila_.empty())
            return std::nullopt;
        std::shared_ptr<Pendente> p = std::move(fila_.front());
        fila_.pop_front();
        return std::make_unique<Incoming>(std::move(p));
    }

    void stop() {
        {
            std::lock_guard<std::mutex> trava(m_);
            parado_ = true;
        }
        tem_.notify_all();
        if (srv_) srv_->stop();
        if (thread_.joinable()) thread_.join();
        // as que ficaram na fila: um 503, para nenhum cliente esperar para sempre
        std::lock_guard<std::mutex> trava(m_);
        for (auto& p : fila_) {
            Saida s;
            s.status = 503;
            s.corpo = "o servidor parou";
            p->respondida = true;
            p->resposta.set_value(std::move(s));
        }
        fila_.clear();
    }

private:
    // numa thread do cpp-httplib: copia a requisição, põe na fila e espera a resposta do programa
    void atende(const httplib::Request& req, httplib::Response& res) {
        auto p = std::make_shared<Pendente>();
        p->metodo = req.method;
        p->caminho = req.path;
        p->corpo = req.body;
        p->cabecalhos = juntaCabecalhos(req.headers);
        for (const auto& [k, v] : req.params) p->consulta[k] = v;
        std::future<Saida> futuro = p->resposta.get_future();
        {
            std::lock_guard<std::mutex> trava(m_);
            if (parado_) {
                res.status = 503;
                return;
            }
            fila_.push_back(p);
        }
        tem_.notify_one();
        if (futuro.wait_for(std::chrono::seconds(120)) != std::future_status::ready) {
            res.status = 504;
            res.set_content("o programa não respondeu a tempo", "text/plain; charset=utf-8");
            return;
        }
        Saida s = futuro.get();
        res.status = s.status;
        for (const auto& [k, v] : s.cabecalhos) res.set_header(k, v);
        res.set_content(std::move(s.corpo), s.tipo);
    }

    std::string                                      host_;
    int                                              porta_;
    std::string                                      cert_, chave_, nomeCert_, nomeChave_;
    std::vector<std::pair<std::string, std::string>> montagens_;
    std::unique_ptr<httplib::Server>                 srv_;
    std::thread                           thread_;
    std::mutex                            m_;
    std::condition_variable               tem_;
    std::deque<std::shared_ptr<Pendente>> fila_;
    bool                                  parado_ = false;
};

}  // namespace

CINZA_EXTENSAO(cinzanet, m) {
    m.funcao("request", &request);
    m.funcao("request_text", &requestText);
    m.funcao("request_bytes", &requestBytes);
    m.classe<Reply>("Reply")
        .metodo("status", &Reply::status)
        .metodo("headers", &Reply::headers)
        .metodo("size", &Reply::size)
        .metodo("text", &Reply::text)
        .metodo("bytes", &Reply::bytes)
        .metodo("save", &Reply::save);
    m.classe<Incoming>("Incoming")
        .metodo("method", &Incoming::method)
        .metodo("path", &Incoming::path)
        .metodo("query", &Incoming::query)
        .metodo("headers", &Incoming::headers)
        .metodo("size", &Incoming::size)
        .metodo("text", &Incoming::text)
        .metodo("bytes", &Incoming::bytes)
        .metodo("respond_text", &Incoming::respondText)
        .metodo("respond_bytes", &Incoming::respondBytes)
        .metodo("respond_file", &Incoming::respondFile);
    m.classe<Server>("Server")
        .construtor<std::string, int32_t>()
        .metodo("tls", &Server::tls)
        .metodo("start", &Server::start)
        .metodo("port", &Server::port)
        .metodo("mount", &Server::mount)
        .metodo("next", &Server::next)
        .metodo("stop", &Server::stop);
}
