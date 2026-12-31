#!/usr/bin/env python3
import json,sys,time
from pathlib import Path
from cryptography.hazmat.primitives.twofactor.totp import TOTP
from cryptography.hazmat.primitives.hashes import SHA1
from playwright.sync_api import sync_playwright
d=Path(__file__).resolve().parent
u=json.loads((d/'synthetic.json').read_text())[int((d/'which').read_text())]
with sync_playwright() as pl:
    b=pl.chromium.launch(headless=True)
    page=b.new_page(ignore_https_errors=True)
    page.goto(sys.argv[1])
    page.locator('#username').fill(u['name'])
    page.locator('#password').fill(u['password'])
    page.locator('#kc-login').click()
    page.locator('#otp').wait_for(timeout=9000)
    code=TOTP(u['otp'].encode(),6,SHA1(),30).generate(int(time.time()))
    page.locator('#otp').fill(code.decode())
    page.locator('#kc-login').click()
    page.wait_for_url('http://127.0.0.1:3005/callback?*',timeout=10000)
    b.close()
