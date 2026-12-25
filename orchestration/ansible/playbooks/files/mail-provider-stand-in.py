"""An invented mail provider for sandbox guests (test-mail-provider.yml). Each port behaves in its own way.

  5870  as it should: TLS with a certificate that the hub trusts
  5871  offers no TLS
  5872  has a certificate from an authority that the hub doesn't know
  5873  has a certificate for another name
  5875  refuses every recipient, the return address too

Everywhere it wants a login, refuses a mail without a sender, refuses refused@… and puts late@… off. What it
hears goes to heard.jsonl next to it: each mail, and the commands of each connection. It sends nothing anywhere.
"""

import base64
import json
from pathlib import Path
import socket
import ssl
import threading

HERE = Path(__file__).resolve().parent
LOGIN = ["user", "in:vented^pass"]
# port: (the certificate, or None for no TLS; refuse every recipient)
PORTS = {5870: ("good", False), 5871: (None, False), 5872: ("unknown", False), 5873: ("othername", False), 5875: ("good", True)}
lock = threading.Lock()


def note(**what):
    with lock, (HERE / "heard.jsonl").open("a") as file:
        file.write(json.dumps(what) + "\n")


def context(name):
    if name is None:
        return None
    made = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    made.load_cert_chain(HERE / f"{name}.crt", HERE / f"{name}.key")
    return made


def talk(port, connection, tls, refuse_all):
    stream, secure, login, mail, words = connection.makefile("rwb"), False, False, {}, []

    def say(text):
        stream.write(text.encode() + b"\r\n")
        stream.flush()

    try:
        say("220 provider")
        while line := stream.readline().decode().rstrip("\r\n"):
            word = line.split()[0].upper()
            words.append(("tls " if secure else "clear ") + word)
            if word == "EHLO":
                say("250-provider")
                if tls and not secure:
                    say("250-STARTTLS")
                say("250 AUTH PLAIN LOGIN")
            elif word == "STARTTLS":
                say("220 go")
                stream.close()
                connection = tls.wrap_socket(connection, server_side=True)
                stream, secure = connection.makefile("rwb"), True
            elif word == "AUTH":
                login = base64.b64decode(line.split()[2]).decode().split("\0")[1:] == LOGIN
                say("235 yes" if login else "535 no")
            elif word == "MAIL":
                mail = {"from": line.split("<")[1].split(">")[0], "to": []}
                say("530 log in first" if not login else "250 ok" if mail["from"] else "501 a sender is needed")
            elif word == "RCPT":
                to = line.split("<")[1].split(">")[0]
                if to.startswith("late@"):
                    say("451 not now")
                elif refuse_all or to.startswith("refused@"):
                    say("550 no such address")
                else:
                    mail["to"].append(to)
                    say("250 ok")
            elif word == "DATA":
                if not mail["to"]:
                    say("503 no recipient")
                    continue
                say("354 go")
                text = []
                while (part := stream.readline()) != b".\r\n":
                    text.append(part.decode(errors="replace"))
                note(port=port, mail=mail, secure=secure, text="".join(text))
                say("250 taken")
            elif word == "RSET":
                say("250 ok")
            else:
                say("221 bye")
                break
    except (OSError, ValueError, IndexError, KeyError) as error:
        words.append(f"! {type(error).__name__}")
    finally:
        note(port=port, words=words)
        connection.close()


def serve(port, tls, refuse_all):
    listener = socket.create_server(("0.0.0.0", port))
    while True:
        connection, _ = listener.accept()
        connection.settimeout(30)
        threading.Thread(target=talk, args=(port, connection, tls, refuse_all), daemon=True).start()


for number, (name, refuse) in PORTS.items():
    threading.Thread(target=serve, args=(number, context(name), refuse)).start()
