"""
flix.py - generic Peplink InControl captive-portal helper (Windows)
===================================================================

What this script is
-------------------
Many long-distance coach operators (Flixbus, some trains, some ferries, hotel
chains, airport lounges, etc.) run their on-board / on-site Wi-Fi through a
Peplink "InControl" captive portal. The portal usually gives each MAC address
a fixed data quota (e.g. 300 MB) and then cuts you off.

This tool automates the exact same "I accept the T&Cs, connect me" HTTP flow
that your browser performs when you click the big blue button on the portal,
and (optionally, Windows-only, needs admin) rotates your Wi-Fi adapter's MAC
address so a new session starts clean.

It is NOT specific to any one operator. On first run it asks you for four
pieces of info that identify *your* network's portal, saves them to a local
config file, and reuses them on every subsequent run.

First-run setup (what you'll be asked for)
------------------------------------------
    1. Wi-Fi SSID
        The network name of the bus/train/lounge Wi-Fi, e.g. "Flixbus BE16".
        Just read it off your system's Wi-Fi list.

    2. Peplink router serial number  (format: NNNN-XXXX-XXXX)
        Printed in the captive-portal URL as "sn=...". You'll see it the
        moment the portal opens in your browser.

    3. Portal host  (e.g. guest7.ic.peplink.com)
        The hostname in the URL bar when the T&C page is showing.

    4. CP key  (starts with "~CP_KEY_")
        The value of the "ssid" OR "cp_id" query parameter in that same URL.
        It's a per-deployment identifier, not a secret.

How to get those values (manual method)
---------------------------------------
    a) Connect to the Wi-Fi (do NOT click "Connect" on the T&C page yet).
    b) Open your browser and go to http://neverssl.com/  - this forces the
       captive portal to take over since it's plain HTTP.
    c) The URL bar will now show something like:

         https://guest7.ic.peplink.com/cp/login.html
             ?client_mac=AA-BB-CC-DD-EE-FF
             &sn=1930-1E2B-BE16
             &ssid=~CP_KEY_nLlOuGBJxj-_s93OyaH_Qg
             &cp_id=~CP_KEY_nLlOuGBJxj-_s93OyaH_Qg
             &time=...&checksum=...

         Copy:
           - host        -> "guest7.ic.peplink.com"
           - sn          -> "1930-1E2B-BE16"
           - cp_key      -> "~CP_KEY_nLlOuGBJxj-_s93OyaH_Qg"

    d) The SSID you just connected to is what you type for "Wi-Fi SSID".

How to get those values (auto method, recommended)
--------------------------------------------------
    Just pick "auto-detect" at the prompt. The script will hit a plain-HTTP
    probe URL, follow the redirect to the portal, and pull all four values
    out of the redirected URL for you. You only have to confirm them.

Legal / ethical
---------------
This script automates the exact HTTP request your browser already makes when
you click "Accept & Connect". Rotating your MAC address to obtain a second
quota on the same paid/free service may violate the operator's terms of
service, and in some jurisdictions may constitute circumvention of an access
control. Only run this on networks you're authorised to use, and take
responsibility for your own usage. The author provides this for educational
and interoperability research purposes.

Requirements
------------
    pip install requests beautifulsoup4
    (Optional) Run PowerShell / cmd as Administrator to enable --rotate-mac.

Usage
-----
    python flix.py                      # first run: interactive setup, then claim
    python flix.py --setup              # re-run setup, overwrite config
    python flix.py --rotate-mac         # rotate MAC if quota exhausted, then claim
    python flix.py --force-rotate       # rotate MAC unconditionally, then claim
    python flix.py --loop --rotate-mac  # auto-reclaim forever
    python flix.py --show-config        # print saved config path + values
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse, parse_qs

import requests
from bs4 import BeautifulSoup


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

CONFIG_DIR = Path.home() / ".flix_connect"
CONFIG_PATH = CONFIG_DIR / "config.json"

PROBE_URLS = [
    "http://connectivitycheck.gstatic.com/generate_204",
    "http://www.msftconnecttest.com/redirect",
    "http://neverssl.com/",
]

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/147.0.0.0 Safari/537.36"
)

CONFIG_KEYS = ("ssid", "router_sn", "portal_host", "cp_key")


def load_config() -> dict | None:
    if not CONFIG_PATH.exists():
        return None
    try:
        with CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if not all(k in data and data[k] for k in CONFIG_KEYS):
            return None
        return data
    except (OSError, ValueError):
        return None


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_PATH.open("w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)
    print(f"[setup] saved to {CONFIG_PATH}")


# ---------------------------------------------------------------------------
# First-run interactive setup
# ---------------------------------------------------------------------------

SETUP_INTRO = """
================================================================
 flix.py first-run setup
================================================================
This script needs four values that identify your bus's / venue's
Peplink captive portal. You only enter them once; they're saved
to:

    {config_path}

You can either:
  [A] Auto-detect     -- you're already connected to the Wi-Fi but
                         haven't clicked "Connect" on the T&C page.
                         The script will probe the portal and pull
                         the values out of the redirect URL.
  [M] Enter manually  -- open a browser, hit http://neverssl.com/,
                         and copy the values out of the portal URL
                         (see the docstring at the top of this file
                         for a worked example).

""".lstrip()


def _prompt(label: str, example: str = "", default: str | None = None) -> str:
    hint = f" [{default}]" if default else (f" (e.g. {example})" if example else "")
    while True:
        val = input(f"{label}{hint}: ").strip()
        if not val and default:
            return default
        if val:
            return val
        print("  (required)")


def _ask_choice(prompt: str, choices: dict[str, str]) -> str:
    keys = "/".join(choices.keys())
    while True:
        ans = input(f"{prompt} [{keys}]: ").strip().lower()
        for k, v in choices.items():
            if ans == k.lower() or ans == v.lower():
                return k.lower()
        print(f"  please answer with one of: {keys}")


def manual_setup() -> dict:
    print()
    print("Manual entry. If you're not sure where to look, see the top-of-")
    print("file docstring - it has a full worked example. Short version:")
    print("  1. connect to the Wi-Fi, DO NOT click Connect on the T&C page")
    print("  2. browse to http://neverssl.com/")
    print("  3. read the values out of the URL bar")
    print()
    ssid = _prompt("Wi-Fi SSID", example="Flixbus BE16")
    portal_host = _prompt("Portal host", example="guest7.ic.peplink.com")
    router_sn = _prompt("Router serial (sn=...)", example="1930-1E2B-BE16")
    cp_key = _prompt("CP key (ssid=~CP_KEY_...)", example="~CP_KEY_nLlOuGBJxj-_s93OyaH_Qg")
    return {
        "ssid": ssid,
        "portal_host": portal_host.replace("https://", "").replace("http://", "").strip("/"),
        "router_sn": router_sn,
        "cp_key": cp_key,
    }


def auto_detect_setup() -> dict | None:
    """
    Probe a plain-HTTP URL, follow the captive-portal redirect, pull
    sn / ssid(=cp_key) / host out of the final URL. If the portal returns
    a login.html page that embeds those same values, we also parse that.

    Returns a dict on success or None on failure (caller should then fall
    back to manual setup).
    """
    print()
    print("Auto-detecting. Make sure you're connected to the Wi-Fi but")
    print("have NOT yet clicked Accept/Connect on the T&C page.")
    input("Press Enter when you're connected... ")

    sess = requests.Session()
    sess.headers.update({"User-Agent": UA})
    final: requests.Response | None = None
    for url in PROBE_URLS:
        try:
            r = sess.get(url, timeout=(3, 6), allow_redirects=True)
        except requests.RequestException as e:
            print(f"[probe] {url}: {type(e).__name__}")
            continue
        print(f"[probe] {url} -> {r.status_code} {r.url}")
        if "peplink.com" in r.url or "login.html" in r.url.lower() or "/cp/" in r.url:
            final = r
            break
        if r.status_code == 204:
            print("[probe] you appear to already be online (no portal).")
            return None

    if final is None:
        print("[probe] no captive-portal redirect detected.")
        return None

    parsed = urlparse(final.url)
    qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
    cp_key = qs.get("ssid") or qs.get("cp_id")
    router_sn = qs.get("sn")
    portal_host = parsed.netloc

    # If query string didn't have them, try to scrape from the HTML (hidden
    # form inputs on login.html have the same values).
    if not (cp_key and router_sn):
        soup = BeautifulSoup(final.text, "html.parser")
        for i in soup.find_all("input"):
            name = i.get("name")
            val = i.get("value", "")
            if name == "sn" and not router_sn:
                router_sn = val
            if name in ("ssid", "cp_id") and not cp_key and val.startswith("~CP_KEY_"):
                cp_key = val

    if not (cp_key and router_sn and portal_host):
        print("[detect] could not extract all values from the portal.")
        print(f"         landed on: {final.url}")
        return None

    ssid = _run_ps(
        "(Get-NetConnectionProfile | Where-Object { $_.InterfaceAlias -eq 'Wi-Fi' } | "
        "Select-Object -ExpandProperty Name) -join ''"
    ).strip() or "(unknown)"

    print()
    print("[detect] found:")
    print(f"    SSID         : {ssid}")
    print(f"    portal host  : {portal_host}")
    print(f"    router sn    : {router_sn}")
    print(f"    cp_key       : {cp_key}")
    print()
    confirm = _ask_choice("Use these values?", {"y": "yes", "n": "no, enter manually"})
    if confirm == "n":
        return None

    if ssid == "(unknown)":
        ssid = _prompt("Wi-Fi SSID (couldn't detect it, please type it)",
                       example="Flixbus BE16")

    return {
        "ssid": ssid,
        "portal_host": portal_host,
        "router_sn": router_sn,
        "cp_key": cp_key,
    }


def run_setup() -> dict:
    print(SETUP_INTRO.format(config_path=CONFIG_PATH))
    mode = _ask_choice("Setup mode", {"a": "auto", "m": "manual"})
    cfg: dict | None = None
    if mode == "a":
        cfg = auto_detect_setup()
        if cfg is None:
            print("[setup] falling back to manual entry.")
    if cfg is None:
        cfg = manual_setup()
    save_config(cfg)
    return cfg


# ---------------------------------------------------------------------------
# Shell helpers (Windows / PowerShell)
# ---------------------------------------------------------------------------

def _run(cmd: list[str]) -> str:
    out = subprocess.run(cmd, capture_output=True, text=True, shell=False)
    return (out.stdout or "") + (out.stderr or "")


def _run_ps(ps: str) -> str:
    return _run(["powershell", "-NoProfile", "-Command", ps])


# ---------------------------------------------------------------------------
# MAC rotation
# ---------------------------------------------------------------------------

def list_wifi_adapters() -> list[str]:
    ps = (
        "Get-NetAdapter -Physical | "
        "Where-Object { $_.MediaType -eq 'Native 802.11' -or "
        "$_.PhysicalMediaType -like '*802.11*' } | "
        "Select-Object -ExpandProperty Name"
    )
    return [line.strip() for line in _run_ps(ps).splitlines() if line.strip()]


def random_locally_administered_mac() -> str:
    first = (random.randint(0x00, 0xFF) & 0xFE) | 0x02
    rest = [random.randint(0x00, 0xFF) for _ in range(5)]
    return "{:02X}{:02X}{:02X}{:02X}{:02X}{:02X}".format(first, *rest)


def rotate_mac_via_windows_randomization(adapter_name: str, ssid: str,
                                         timeout: int = 60) -> str:
    """
    Rotate per-SSID random MAC on modern Intel/Killer drivers by rerolling
    the RandomMacSeed registry value and bouncing the adapter.
    Needs Administrator.
    """
    import tempfile
    script = f'''
$ErrorActionPreference = 'Continue'
$AdapterName = '{adapter_name}'
$Ssid        = '{ssid}'

$ad = Get-NetAdapter -Name $AdapterName -ErrorAction Stop
$guid    = $ad.DeviceID
$regPath = "SOFTWARE\\Microsoft\\WlanSvc\\Interfaces\\$guid"
$keyPath = "HKLM:\\$regPath"

$before = $ad.MacAddress
Write-Output "BEFORE=$before"

try {{
    $null = Get-ItemProperty $keyPath -Name RandomMacSeed -ErrorAction Stop
    Set-ItemProperty -Path $keyPath -Name RandomMacSeed -Value ([byte[]](1..16)) -Type Binary -ErrorAction Stop
}} catch {{
    $admins = New-Object System.Security.Principal.SecurityIdentifier(
        [Security.Principal.WellKnownSidType]::BuiltinAdministratorsSid, $null)
    try {{
        $k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey(
            $regPath,
            [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree,
            [System.Security.AccessControl.RegistryRights]::TakeOwnership)
        $a = $k.GetAccessControl([System.Security.AccessControl.AccessControlSections]::Owner)
        $a.SetOwner($admins); $k.SetAccessControl($a); $k.Close()
        $k = [Microsoft.Win32.Registry]::LocalMachine.OpenSubKey(
            $regPath,
            [Microsoft.Win32.RegistryKeyPermissionCheck]::ReadWriteSubTree,
            [System.Security.AccessControl.RegistryRights]::ChangePermissions)
        $a = $k.GetAccessControl()
        $rule = New-Object System.Security.AccessControl.RegistryAccessRule(
            $admins, [System.Security.AccessControl.RegistryRights]::FullControl,
            [System.Security.AccessControl.InheritanceFlags]::ContainerInherit,
            [System.Security.AccessControl.PropagationFlags]::None,
            [System.Security.AccessControl.AccessControlType]::Allow)
        $a.SetAccessRule($rule); $k.SetAccessControl($a); $k.Close()
    }} catch {{
        Write-Output "ACL_FAIL=$($_.Exception.Message)"
    }}
}}

$newSeed = New-Object byte[] 16
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($newSeed)
try {{
    Set-ItemProperty -Path $keyPath -Name RandomMacSeed -Value ([byte[]]$newSeed) -Type Binary -ErrorAction Stop
    Write-Output "SEED_WRITTEN=1"
}} catch {{
    Write-Output "SEED_WRITE_FAIL=$($_.Exception.Message)"
}}

netsh wlan set profileparameter name="$Ssid" randomization=yes | Out-Null

Disable-NetAdapter -Name $AdapterName -Confirm:$false
Start-Sleep -Seconds 3
Enable-NetAdapter -Name $AdapterName -Confirm:$false
Start-Sleep -Seconds 4
netsh wlan connect name="$Ssid" | Out-Null
Start-Sleep -Seconds 3

Write-Output "AFTER=$((Get-NetAdapter -Name $AdapterName).MacAddress)"
'''
    with tempfile.NamedTemporaryFile("w", suffix=".ps1", delete=False,
                                     encoding="utf-8") as f:
        f.write(script)
        path = f.name
    try:
        out = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", path])
    finally:
        try: os.unlink(path)
        except OSError: pass

    if "Requested registry access is not allowed" in out or "Access is denied" in out:
        raise RuntimeError("Not elevated. Run from an Administrator shell.\n" + out)

    wait_for_dhcp(timeout=timeout)

    before = re.search(r"BEFORE=([0-9A-Fa-f-]+)", out)
    after = re.search(r"AFTER=([0-9A-Fa-f-]+)", out)
    if not before or not after:
        raise RuntimeError("Rotation did not return MAC values. Output:\n" + out)
    if before.group(1).upper() == after.group(1).upper():
        raise RuntimeError(f"MAC did not change (still {before.group(1)}).\n{out}")
    return after.group(1)


def wait_for_dhcp(timeout: int = 30) -> None:
    end = time.time() + timeout
    while time.time() < end:
        out = _run_ps(
            "$cfg = Get-NetIPConfiguration -InterfaceAlias 'Wi-Fi' -ErrorAction SilentlyContinue;"
            "$ip = $cfg.IPv4Address | Where-Object { $_.IPAddress -notlike '169.*' } | Select -First 1;"
            "if ($ip -and $cfg.IPv4DefaultGateway) { 'OK' } else { 'WAIT' }"
        )
        if "OK" in out:
            return
        time.sleep(1)


# ---------------------------------------------------------------------------
# Captive portal claim
# ---------------------------------------------------------------------------

def build_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": UA,
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,"
                   "image/avif,image/webp,image/apng,*/*;q=0.8"),
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate, br",
        "Upgrade-Insecure-Requests": "1",
    })
    return s


def trigger_captive_portal(sess: requests.Session) -> requests.Response | None:
    for url in PROBE_URLS:
        try:
            r = sess.get(url, timeout=(3, 6), allow_redirects=True)
        except requests.RequestException as e:
            print(f"[probe] {url}: {type(e).__name__}")
            continue
        print(f"[probe] {url} -> {r.status_code} {r.url}")
        if "peplink.com" in r.url or "peplink" in r.text.lower():
            return r
        if url.endswith("/generate_204") and r.status_code == 204:
            print("[probe] already online")
            return None
        if "Microsoft Connect Test" in r.text and r.status_code == 200:
            print("[probe] already online")
            return None
    return None


def parse_login_form(html: str, base_url: str) -> tuple[str, dict[str, str]]:
    soup = BeautifulSoup(html, "html.parser")
    login_form = None
    fallback_form = None
    signature = {"checksum", "cp_info", "time"}
    for f in soup.find_all("form"):
        names = {i.get("name") for i in f.find_all("input") if i.get("name")}
        inputs = {i.get("name"): i.get("value", "") for i in f.find_all("input")}
        if inputs.get("command") == "login":
            login_form = f
            break
        if signature.issubset(names) and fallback_form is None:
            fallback_form = f
    if login_form is None:
        login_form = fallback_form
    if login_form is None:
        raise RuntimeError(
            "Could not find a claim <form> in login.html "
            "(no command=login and no form carrying checksum+cp_info+time)"
        )
    action = login_form.get("action") or base_url
    post_url = urljoin(base_url, action)
    fields: dict[str, str] = {}
    for i in login_form.find_all("input"):
        name = i.get("name")
        if not name:
            continue
        fields[name] = i.get("value", "")
    fields.pop("agree_tnc", None)
    fields.setdefault("command", "login")
    required = {"command", "cp_info", "time", "checksum"}
    missing = required - fields.keys()
    if missing:
        raise RuntimeError(f"Login form missing required fields: {missing}")
    return post_url, fields


def maybe_follow_to_login_html(sess: requests.Session,
                               resp: requests.Response) -> requests.Response:
    if "<form" in resp.text and "command" in resp.text and "login" in resp.text:
        return resp
    if "/cp/" in resp.url:
        login_url = re.sub(r"/cp/(?:index\.html)?(\?|$)",
                           r"/cp/login.html\1", resp.url, count=1)
        if login_url == resp.url and resp.url.endswith("/cp/"):
            login_url = resp.url.replace("/cp/", "/cp/login.html")
        print(f"[portal] fetching login.html: {login_url}")
        return sess.get(login_url, timeout=10)
    return resp


def claim_wifi(cfg: dict, verbose: bool = False) -> bool:
    sess = build_session()
    landed = trigger_captive_portal(sess)
    if landed is None:
        print("[done] already online / no portal")
        return True

    page = maybe_follow_to_login_html(sess, landed)
    last_err: Exception | None = None
    post_url = None
    fields = None
    for attempt in range(4):
        try:
            post_url, fields = parse_login_form(page.text, page.url)
            break
        except RuntimeError as e:
            last_err = e
            wait_s = 1.5 * (attempt + 1)
            print(f"[portal] claim form not found ({attempt + 1}/4), "
                  f"retrying in {wait_s:.1f}s...")
            time.sleep(wait_s)
            try:
                page = sess.get(page.url, timeout=10)
            except Exception as re_err:
                print(f"[portal] refetch failed: {re_err}")

    if post_url is None or fields is None:
        print(f"[error] {last_err}")
        return False

    print(f"[portal] POST -> {post_url}")
    if verbose:
        safe = {k: (v[:40] + "...") if len(v) > 45 else v for k, v in fields.items()}
        print(f"[portal] fields: {safe}")

    r = sess.post(
        post_url,
        data=fields,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": f"https://{cfg['portal_host']}",
            "Referer": page.url,
        },
        timeout=15,
        allow_redirects=True,
    )
    print(f"[portal] login response: {r.status_code} {r.url}")

    try:
        check = requests.get("http://connectivitycheck.gstatic.com/generate_204",
                             timeout=8)
        if check.status_code == 204:
            print("[verify] online")
            return True
    except requests.RequestException as e:
        print(f"[verify] no internet: {e}")
    return False


# ---------------------------------------------------------------------------
# Quota polling
# ---------------------------------------------------------------------------

_quota_unreachable_streak = 0


def peplink_quota_state(cfg: dict) -> dict:
    global _quota_unreachable_streak
    try:
        mac = _run_ps("(Get-NetAdapter -Name 'Wi-Fi').MacAddress").strip()
        url = (
            f"https://{cfg['portal_host']}/cp/session/resume"
            f"?client_mac={mac}"
            f"&sn={cfg['router_sn']}"
            f"&ssid={cfg['cp_key']}"
            f"&cp_id={cfg['cp_key']}"
            "&time=1&checksum=0"
        )
        r = requests.get(url, timeout=8)
        try:
            j = r.json()
        except ValueError:
            _quota_unreachable_streak = 0
            return {"error": "no_session", "mac": mac}
        _quota_unreachable_streak = 0
        session = j.get("session") or {}
        return {
            "exhausted": bool(j.get("quota_exceed")) or session.get("client_logout", False),
            "remain_kb": session.get("remain_bandwidth"),
            "remain_s": session.get("remain_time"),
            "mac": mac,
        }
    except Exception as e:
        _quota_unreachable_streak += 1
        return {"error": type(e).__name__,
                "unreachable_count": _quota_unreachable_streak}


def fmt_quota(state: dict) -> str:
    if state.get("error"):
        return f"portal unreachable ({state['error']})"
    kb = state.get("remain_kb")
    s = state.get("remain_s")
    mac = state.get("mac", "?")
    if kb is None:
        return f"MAC={mac} no session"
    mb = kb / 1024
    hours = (s or 0) / 3600
    exh = " EXHAUSTED" if state.get("exhausted") else ""
    return f"MAC={mac}  remaining: {mb:.1f} MB  expires in: {hours:.1f} h{exh}"


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(
        description="Generic Peplink captive-portal auto-connector.")
    ap.add_argument("--setup", action="store_true",
                    help="Re-run first-time setup, overwriting saved config.")
    ap.add_argument("--show-config", action="store_true",
                    help="Print the current saved config and exit.")
    ap.add_argument("--rotate-mac", action="store_true",
                    help="Rotate MAC when quota is exhausted (needs admin).")
    ap.add_argument("--force-rotate", action="store_true",
                    help="Rotate MAC unconditionally before claiming.")
    ap.add_argument("--adapter", default=None,
                    help="Wi-Fi adapter name (auto-detected if omitted).")
    ap.add_argument("--loop", action="store_true",
                    help="Keep rotating + reclaiming forever.")
    ap.add_argument("--loop-sleep", type=int, default=30)
    ap.add_argument("--poll-interval", type=int, default=60)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()

    if args.show_config:
        cfg = load_config()
        print(f"config path: {CONFIG_PATH}")
        if cfg is None:
            print("(no config saved yet)")
            return 0
        for k in CONFIG_KEYS:
            print(f"  {k:12} = {cfg.get(k)}")
        return 0

    cfg = None if args.setup else load_config()
    if cfg is None:
        cfg = run_setup()

    def do_rotate():
        adapter = args.adapter
        if not adapter:
            adapters = list_wifi_adapters()
            if not adapters:
                print("[mac] no Wi-Fi adapter found")
                sys.exit(2)
            adapter = adapters[0]
            print(f"[mac] auto-selected adapter: {adapter}")
        old_mac = _run_ps(f"(Get-NetAdapter -Name '{adapter}').MacAddress").strip()
        print(f"[mac] rotating {adapter} on SSID '{cfg['ssid']}'")
        new_mac = rotate_mac_via_windows_randomization(adapter, cfg["ssid"])
        print(f"[mac] {old_mac} -> {new_mac}")

    startup = peplink_quota_state(cfg)
    print(f"[startup] {fmt_quota(startup)}")

    if args.force_rotate:
        do_rotate()
    elif args.rotate_mac and (startup.get("exhausted") or
                              (startup.get("remain_kb") is None
                               and not startup.get("error"))):
        do_rotate()

    ok = claim_wifi(cfg, verbose=args.verbose)
    state = peplink_quota_state(cfg)
    print(f"[status] {fmt_quota(state)}")

    if args.loop:
        while True:
            if not ok:
                time.sleep(args.loop_sleep)
            else:
                last_kb = None
                while True:
                    time.sleep(args.poll_interval)
                    state = peplink_quota_state(cfg)
                    kb = state.get("remain_kb")
                    if kb != last_kb or state.get("error"):
                        print(f"[loop] {fmt_quota(state)}")
                        last_kb = kb
                    if state.get("exhausted"):
                        print("[loop] quota exhausted -> rotating MAC")
                        break
                    if state.get("unreachable_count", 0) >= 3:
                        print("[loop] portal unreachable 3x -> rotating MAC")
                        break
            try:
                do_rotate()
            except Exception as e:
                print(f"[loop] rotate failed: {e}")
                time.sleep(args.loop_sleep)
                continue
            ok = claim_wifi(cfg, verbose=args.verbose)
            print(f"[status] {fmt_quota(peplink_quota_state(cfg))}")

    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
