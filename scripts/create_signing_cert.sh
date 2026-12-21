#!/usr/bin/env bash
set -euo pipefail

# Creates a self-signed local Code Signing certificate in the user's login keychain
# so macOS TCC permissions (Accessibility, Screen Recording, Microphone) persist across rebuilds.

CERT_NAME="${JARVIS_CODESIGN_IDENTITY:-JARVIS Local Signer}"
KEYCHAIN="$HOME/Library/Keychains/login.keychain-db"

if security find-identity -v -p codesigning "$KEYCHAIN" | grep -Fq "\"$CERT_NAME\""; then
  echo "Code signing identity '$CERT_NAME' already exists in $KEYCHAIN."
  exit 0
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

cat > "$TMP_DIR/openssl.cnf" <<EOF
[ req ]
distinguished_name = req_distinguished_name
prompt = no
x509_extensions = v3_codesign

[ req_distinguished_name ]
CN = $CERT_NAME

[ v3_codesign ]
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
basicConstraints = critical, CA:false
subjectKeyIdentifier = hash
EOF

openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout "$TMP_DIR/key.pem" \
  -out "$TMP_DIR/cert.pem" \
  -days 3650 \
  -config "$TMP_DIR/openssl.cnf" \
  >/dev/null 2>&1

PASS="jarvis-local-cert"
openssl pkcs12 -export \
  -inkey "$TMP_DIR/key.pem" \
  -in "$TMP_DIR/cert.pem" \
  -out "$TMP_DIR/cert.p12" \
  -passout "pass:$PASS" \
  -legacy >/dev/null 2>&1 || openssl pkcs12 -export \
  -inkey "$TMP_DIR/key.pem" \
  -in "$TMP_DIR/cert.pem" \
  -out "$TMP_DIR/cert.p12" \
  -passout "pass:$PASS" >/dev/null 2>&1

security import "$TMP_DIR/cert.p12" -k "$KEYCHAIN" -P "$PASS" -T /usr/bin/codesign
security add-trusted-cert -p codeSign -k "$KEYCHAIN" "$TMP_DIR/cert.pem" || true

echo "Created '$CERT_NAME'. Now run ./scripts/install_app.sh so rebuilds preserve macOS permissions."
