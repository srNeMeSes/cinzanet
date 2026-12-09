#!/bin/bash
# Os certificados dos testes do CinzaNet: uma autoridade de teste e dois certificados assinados por
# ela (um para localhost/127.0.0.1, outro para um nome que não confere), por 100 anos. A chave da
# autoridade é apagada no fim: ninguém assina outro certificado com ela. Rodado uma vez; o resultado
# está no repositório (só para os testes: as chaves são públicas).
set -e
# (MSYS2_ARG_CONV_EXCL: no Git Bash do Windows, o -subj "/CN=..." não vira um caminho)
O=${OPENSSL:-openssl}
D="$(cd "$(dirname "$0")" && pwd)"

cd "$D"
cat > ca.cnf <<'EOF'
[req]
distinguished_name = dn
prompt = no
x509_extensions = v3_ca
[dn]
CN = CinzaNet Test CA
[v3_ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
EOF
cat > folha.cnf <<'EOF'
[folha]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = DNS:localhost, IP:127.0.0.1
[outro]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = DNS:outro.example
EOF
MSYS2_ARG_CONV_EXCL='*' "$O" req -x509 -newkey rsa:2048 -nodes -keyout ca.key -out ca.pem -days 36500 -config ca.cnf
for n in servidor outro; do
  ext=folha; [ "$n" = outro ] && ext=outro
  MSYS2_ARG_CONV_EXCL='*' "$O" req -newkey rsa:2048 -nodes -keyout $n.key -out $n.csr -subj "/CN=$n"
  MSYS2_ARG_CONV_EXCL='*' "$O" x509 -req -in $n.csr -CA ca.pem -CAkey ca.key -CAcreateserial -out $n.pem -days 36500 \
    -extfile folha.cnf -extensions $ext
done
rm -f *.csr *.srl ca.key ca.cnf folha.cnf
