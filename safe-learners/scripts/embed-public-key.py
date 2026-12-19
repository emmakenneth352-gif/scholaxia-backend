#!/usr/bin/env python
"""Embed the backend Ed25519 verification key into SafeLearners.Core.

The backend derives the signing key from SECRET_KEY with HKDF (see
app/core/sl_signing.py). Run this script whenever SECRET_KEY or
SL_SIGNING_KEY_SEED changes, then rebuild the Windows apps:

    .venv/Scripts/python.exe safe-learners/scripts/embed-public-key.py
"""
import base64
import hashlib
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, ROOT)

from app.core import sl_signing  # noqa: E402

target = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Core", "Constants.cs")
source = open(target, encoding="utf-8").read()

pub = sl_signing.public_key_b64()
kid = sl_signing.key_id()

source = re.sub(
    r'public const string EmbeddedPublicKeyB64 = "[^"]*";',
    f'public const string EmbeddedPublicKeyB64 = "{pub}";',
    source,
)
source = re.sub(
    r'public const string EmbeddedKeyId = "[^"]*";',
    f'public const string EmbeddedKeyId = "{kid}";',
    source,
)
open(target, "w", encoding="utf-8").write(source)
print("Embedded Ed25519 public key:")
print("  public_key_b64 =", pub)
print("  key_id         =", kid)
print("Rebuild the Windows apps to pick up the new key.")
