#!/usr/bin/python3
"""A stand-in for GitHub's App token API, for test-agent-host-github.yml only.

  github-api-stand-in.py PORT PUBLIC_KEY_PEM APP_ID INSTALLATION_ID APP_NAME

POST /app/installations/ID/access_tokens checks the JWT as GitHub does
(RS256 with the App's public key, the App id as issuer, at most ten minutes)
and answers with a made-up token valid for an hour, narrowed as asked.
GET /app and GET /app/installations/ID check the JWT the same way and answer with
the App's name and rights: those in the file PUBLIC_KEY_PEM.rights if it is there.
GET /installation/repositories names the repositories that the App is installed on.
DELETE /installation/token revokes the token. Listens on 127.0.0.1 only.
"""

import base64
import datetime as dt
import json
from pathlib import Path
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

PORT, (KEY, APP_ID, INSTALLATION, APP_NAME) = int(sys.argv[1]), sys.argv[2:6]
PUBLIC = serialization.load_pem_public_key(open(KEY, "rb").read())
ISSUED: set[str] = set()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def problem(authorization):
    try:
        header, payload, signature = authorization.removeprefix("Bearer ").split(".")
        PUBLIC.verify(unb64(signature), f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(unb64(payload))
    except Exception:
        return "A JSON web token could not be decoded"
    now = int(dt.datetime.now().timestamp())
    if claims.get("iss") != APP_ID or not claims["iat"] <= now < claims["exp"] or claims["exp"] - claims["iat"] > 600:
        return "'Expiration time' claim ('exp') is too far in the future or the token expired"
    return ""


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, body=None):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/installation/repositories"):
            return self.reply(200, {"repositories": [{"name": "lab-config"}]})
        if self.path not in ("/app", f"/app/installations/{INSTALLATION}"):
            return self.reply(404, {"message": "Not Found"})
        error = problem(self.headers.get("Authorization", ""))
        if error:
            return self.reply(401, {"message": error})
        rights = Path(f"{KEY}.rights")
        self.reply(200, {"id": int(APP_ID), "slug": APP_NAME, "name": APP_NAME, "repository_selection": "selected",
                         "permissions": json.loads(rights.read_text()) if rights.exists() else {"metadata": "read", "contents": "write"}})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path != f"/app/installations/{INSTALLATION}/access_tokens":
            return self.reply(404, {"message": "Not Found"})
        error = problem(self.headers.get("Authorization", ""))
        if error:
            return self.reply(401, {"message": error})
        token = "ghs_standin" + secrets.token_hex(16)
        ISSUED.add(token)
        expires = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
        self.reply(201, {"token": token, "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ"),
                         "permissions": body.get("permissions", {}), "repository_selection": "selected" if "repositories" in body else "all",
                         **({"repositories": [{"name": name} for name in body["repositories"]]} if "repositories" in body else {})})

    def do_DELETE(self):
        token = self.headers.get("Authorization", "").removeprefix("token ")
        if self.path != "/installation/token" or token not in ISSUED:
            return self.reply(401, {"message": "Bad credentials"})
        ISSUED.discard(token)
        self.reply(204)


ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
