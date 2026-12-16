"""Prepare a live demonstration of the platform (D27). Run after the platform is up.

    python -m credential_verification.demo_setup --run <platform run folder>

Through the gateway's normal API (nothing is written to the chain directly), it:
  1. registers one institution, "Synthetic University of Example", on the chain
     (a real REGISTER_ISSUER transaction, finalised by the hybrid committee);
  2. creates a verifier token ("employer-demo");
  3. adds one synthetic student (off-chain);
  4. writes two synthetic certificate PDFs into <run>/demo_files/:
       certificate_Asha_Example.pdf            the document to issue
       certificate_Asha_Example_EDITED.pdf     the same certificate with the grade changed
                                               (looks almost identical; used to show tampering)
  5. saves the tokens and the student id in <run>/gateway/demo_tokens.txt and prints them.

The tokens are laboratory tokens for a local, synthetic demonstration; they are printed
on purpose so they can be pasted into the page.
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

INSTITUTION = "Synthetic University of Example"
STUDENT = {"full_name": "Asha Example", "birth_date": "2003-04-17",
           "programme": "BSc Computer Science"}


# Talk to the local gateway directly: on Windows, urllib otherwise follows the system proxy
# settings (VPN / proxy software), which may not pass requests to 127.0.0.1.
_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http(url, method, path, body=None, token=None, timeout=60):
    req = urllib.request.Request(url + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with _DIRECT.open(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def pdf_text(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


# Standard Helvetica / Helvetica-Bold advance widths (1/1000 em) for ASCII 32-126,
# from the Adobe core-font metrics; used only to centre the text lines.
_HELV = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
         *[556] * 10, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778,
         722, 278, 500, 667, 556, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667,
         667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556, 556, 278, 556, 556, 222,
         222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500,
         334, 260, 334, 584]
_HELV_B = [278, 333, 474, 556, 556, 889, 722, 238, 333, 333, 389, 584, 278, 333, 278, 278,
           *[556] * 10, 333, 333, 584, 584, 584, 611, 975, 722, 722, 722, 722, 667, 611, 778,
           722, 278, 556, 722, 611, 833, 722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667,
           667, 611, 333, 278, 333, 584, 556, 333, 556, 611, 556, 611, 556, 333, 611, 611, 278,
           278, 556, 278, 889, 611, 611, 611, 611, 389, 556, 333, 611, 556, 778, 556, 556, 500,
           389, 280, 389, 584]


def text_width(text, size, bold):
    table = _HELV_B if bold else _HELV
    return sum(table[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in text) * size / 1000


def make_pdf(lines):
    """A one-page PDF (A4) built by hand: a border and centred text lines.
    lines = [(font_size, bold, text), ...] from top to bottom."""
    width, y = 595, 700
    ops = ["0.15 0.25 0.45 RG 3 w 36 36 523 770 re S", "0.6 w 46 46 503 750 re S", "BT"]
    for size, bold, text in lines:
        if text:
            x = max(50, (width - text_width(text, size, bold)) / 2)
            grey = "0.45 g" if size <= 9 else "0 g"
            ops.append(f"{grey} /{'F2' if bold else 'F1'} {size} Tf 1 0 0 1 {x:.1f} {y} Tm "
                       f"({pdf_text(text)}) Tj")
        y -= size + 16
    ops.append("ET")
    content = "\n".join(ops).encode("latin-1")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>",
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>"]
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


def certificate(grade):
    return make_pdf([
        (26, True, INSTITUTION),
        (9, False, "SYNTHETIC INSTITUTION - RESEARCH PROTOTYPE - NOT A REAL CREDENTIAL"),
        (10, False, ""),
        (14, False, "This is to certify that"),
        (24, True, STUDENT["full_name"]),
        (14, False, "has been awarded the degree of"),
        (20, True, "Bachelor of Science (Computer Science)"),
        (14, False, f"with {grade}"),
        (14, False, "on 1 July 2026"),
        (10, False, ""),
        (11, False, "Certificate no. SUE-2026-000123"),
        (11, False, "Registrar, Synthetic University of Example"),
    ])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True, help="platform run folder (printed by make_compose)")
    ap.add_argument("--url", default="http://127.0.0.1:8080")
    a = ap.parse_args()
    tok_path = os.path.join(a.run, "gateway", "demo_tokens.txt")
    if os.path.exists(tok_path):
        print("This run is already set up. Tokens:\n")
        print(open(tok_path).read())
        return
    end = time.time() + 120
    print("waiting for the gateway at", a.url, "...")
    last = None
    while True:                                  # wait for the gateway and the nodes
        try:
            s, h = http(a.url, "GET", "/api/health", timeout=5)
            if s == 200 and h.get("node"):
                break
            last = f"HTTP {s}: {h}"
        except (OSError, ValueError) as e:
            last = repr(e)
        if time.time() > end:
            sys.exit(f"The gateway is not answering at {a.url} (last error: {last}). "
                     "Is the platform running?")
        time.sleep(2)
    print("gateway is up; registering the institution (waits for the block to be final) ...")
    reg_file = os.path.join(a.run, "gateway", "regulator_token.txt")
    while not os.path.exists(reg_file) and time.time() < end:
        time.sleep(1)
    reg = open(reg_file).read().strip()
    s, inst = http(a.url, "POST", "/api/institutions", {"name": INSTITUTION}, reg)
    if s != 200:
        sys.exit(f"registering the institution failed: {s} {inst}")
    print(f"1. {INSTITUTION} registered on the chain as {inst['issuer_id']} "
          f"(transaction final: {inst['final']}, block {inst['height']})")
    s, ver = http(a.url, "POST", "/api/verifiers", {"label": "employer-demo"}, reg)
    s, stu = http(a.url, "POST", "/api/students", STUDENT, inst["token"])
    if s != 200:
        sys.exit(f"adding the student failed: {s} {stu}")
    print(f"2. synthetic student {STUDENT['full_name']} added off-chain as {stu['student_id']}")
    files = os.path.join(a.run, "demo_files")
    os.makedirs(files, exist_ok=True)
    good, edited = certificate("First Class"), certificate("Distinction")
    with open(os.path.join(files, "certificate_Asha_Example.pdf"), "wb") as f:
        f.write(good)
    with open(os.path.join(files, "certificate_Asha_Example_EDITED.pdf"), "wb") as f:
        f.write(edited)
    print(f"3. sample certificates written to {files}")
    text = (f"Regulator token:   {reg}\n"
            f"Institution token: {inst['token']}   ({INSTITUTION}, {inst['issuer_id']})\n"
            f"Verifier token:    {ver.get('token')}\n"
            f"Student id:        {stu['student_id']}   ({STUDENT['full_name']})\n"
            f"Sample files:      {files}\n")
    fd = os.open(tok_path, os.O_WRONLY | os.O_CREAT, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    print("\n" + text)
    print(f"Open {a.url}/ in the browser and paste the institution token.")


if __name__ == "__main__":
    main()
