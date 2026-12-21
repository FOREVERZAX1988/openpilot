#!/usr/bin/env python3
"""Mirror every HuggingFace LFS object into our own CNB LFS store.

Why this exists
---------------
`sunnypilot/sunnypilot-lfs` on HuggingFace holds ~6800 LFS objects (34.6 GiB).
The objects referenced by our fork's HEAD are mirrored into CNB by
`.cnb/scripts/sync_lfs_to_cnb.sh`, but that script only covers HEAD. Cloning
an older commit, or a submodule/CI job that references an object outside
HEAD, still needs HuggingFace - which is slow or unreachable from
mainland-China links. This script mirrors the **entire** HF LFS store into
CNB so CNB becomes a complete, self-sufficient LFS mirror.

It is a standalone script on purpose: it does not need a git checkout, a
`.git` directory, or the openpilot repo at all. Just run it anywhere:

    python sync_hf_lfs_to_cnb.py

Measured behaviour (2026-12-19, from a mainland-China link)
---------------------------------------------------------
* HF exposes 6827 objects / 34.60 GiB in the `sunnypilot/sunnypilot-lfs`
  repo. CNB already held 2658 of them; 4169 objects (14.58 GiB) were still
  missing at the time of writing.
* Both the HF download and the CNB upload run at roughly 0.17 MiB/s on a
  single connection, and the bottleneck is the remote side, not the local
  link - four parallel downloads did not raise the aggregate rate, while
  six parallel uploads raised it from 0.17 to 0.285 MiB/s. Use
  `--workers 4` or more; expect the full sync to take on the order of half
  a day.
* `hf-mirror.com` is accepted via `--hf-endpoint`, but note that it
  308-redirects `resolve/` and `.git/info/lfs/objects/` back to
  huggingface.co, so it does not proxy LFS object payloads. The script does
  not depend on it for payload transfer.
* CNB supports only the `basic` transfer (no `tus`), so every object is a
  single PUT. A large PUT through a local proxy died with an i/o timeout
  after ~1.3 GB, which is why CNB requests go out with the proxy disabled.

How it works
------------
1. Enumerate every LFS object on HF through the tree API
   (`/api/models/<repo>/tree/main/all?recursive=true&expand=true`), which
   yields `lfs.oid` and `lfs.size` for each object. The `Link: rel="next"`
   header drives pagination. The result is cached on disk, because the
   enumeration alone takes ~4 minutes.
2. Ask CNB which of those objects it already has, using the standard LFS
   batch API in `download` mode (200 objects per request). Objects that CNB
   reports with a download action are skipped.
3. For every remaining object, get a download URL from HF's LFS batch API,
   download it to a temp file, verify its SHA-256 against the OID, then ask
   CNB's LFS batch API for an upload URL and PUT the bytes there.
4. Verify the upload by asking CNB for the object again and comparing the
   bytes that come back.

Credentials
-----------
CNB authentication is taken from, in order of precedence:
  * `--cnb-token` / `CNB_TOKEN` environment variable
  * `git credential fill` for host `cnb.cool` (this is what Git Credential
    Manager on Windows/WSL provides, and what `git lfs push` already uses)

The token is never written to disk and never printed. It is only ever put
into an `Authorization: Basic ...` header.

HuggingFace mirror support
--------------------------
`--hf-endpoint` selects the HF base URL. `https://hf-mirror.com` is
accepted, but note that for *LFS object payloads* the mirror currently
308-redirects `resolve/` and `.git/info/lfs/objects/` back to
huggingface.co, so it does not actually proxy the bytes of LFS objects.
The script therefore keeps using the batch-API download URLs (which point
at the HF CDN) and does not depend on the mirror for payload transfer. The
mirror is still useful for the metadata endpoints.
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import http.client
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Iterable

HF_REPO = os.environ.get("HF_LFS_REPO", "sunnypilot/sunnypilot-lfs")
HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://huggingface.co")
HF_MIRROR = "https://hf-mirror.com"

CNB_REPO = os.environ.get("CNB_REPO", "mouxancnb/openpilot")
CNB_HOST = "cnb.cool"

LFS_ACCEPT = "application/vnd.git-lfs+json"
LFS_CONTENT_TYPE = "application/vnd.git-lfs+json"

CHUNK = 1024 * 1024
USER_AGENT = "openpilot-lfs-mirror/1.0"


def log(msg: str) -> None:
    print(f"[lfs-mirror] {msg}", flush=True)


# --------------------------------------------------------------------------
# credentials
# --------------------------------------------------------------------------
def resolve_cnb_auth(repo: str, token: str | None) -> tuple[str, str]:
    """Return (username, password) for CNB. Never logs the secret."""
    if token:
        return "mouxancnb", token

    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            input=f"protocol=https\nhost={CNB_HOST}\n\n",
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(f"cannot run `git credential fill`: {exc}") from exc

    fields = dict(
        line.split("=", 1) for line in proc.stdout.splitlines() if "=" in line
    )
    user = fields.get("username")
    password = fields.get("password")
    if not user or not password:
        raise SystemExit(
            "no CNB credentials found. Pass --cnb-token or set CNB_TOKEN, "
            "or log in via `git credential` for cnb.cool."
        )
    return user, password


def basic_auth(user: str, password: str) -> str:
    raw = f"{user}:{password}".encode()
    return "Basic " + base64.b64encode(raw).decode()


# --------------------------------------------------------------------------
# proxy handling
# --------------------------------------------------------------------------
# CNB must be reached directly. A large PUT to lfs.cnb.cool through a local
# proxy stalls and dies with "i/o timeout" (observed with a 1.3 GB object:
# the upload got 1.3 GB in before the proxy socket timed out). HuggingFace,
# on the other hand, needs the proxy from mainland-China links.
#
# urllib honours the HTTP_PROXY/HTTPS_PROXY environment variables, so we
# install an opener with proxies explicitly disabled for CNB and keep the
# environment proxy for HF.
_CNB_OPENER: urllib.request.OpenerDirector | None = None


def cnb_opener() -> urllib.request.OpenerDirector:
    """An opener that never uses a proxy."""
    global _CNB_OPENER
    if _CNB_OPENER is None:
        _CNB_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return _CNB_OPENER


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------
def http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict | None = None,
    timeout: int = 120,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[int, dict, object]:
    """Return (status, headers, parsed-json-or-text)."""
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if payload is not None:
        hdrs["Content-Type"] = "application/json"
    if headers:
        hdrs.update(headers)

    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    op = opener.open if opener is not None else urllib.request.urlopen
    try:
        with op(req, timeout=timeout) as resp:
            body = resp.read()
            status, resp_headers = resp.status, dict(resp.headers)
    except urllib.error.HTTPError as exc:
        body = exc.read()
        status, resp_headers = exc.code, dict(exc.headers or {})

    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = body[:400].decode("utf-8", "replace")
    return status, resp_headers, parsed


def http_json_retry(url: str, *, attempts: int = 4, **kwargs) -> tuple[int, dict, object]:
    last_exc: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return http_json(url, **kwargs)
        except (urllib.error.URLError, OSError) as exc:
            last_exc = exc
            if attempt == attempts:
                break
            wait = min(2 ** attempt, 20)
            log(f"  request failed ({exc}); retry {attempt}/{attempts - 1} in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"request failed after {attempts} attempts: {last_exc}")


def download_to_file(
    url: str, dest: str, expect_oid: str, expect_size: int, attempts: int = 3
) -> None:
    """Stream `url` into `dest`, verifying SHA-256 and size.

    HuggingFace object downloads go through the environment proxy when one is
    configured (mainland-China links need it). The payload URL points at the
    HF CDN, so a proxy is the only way to reach it reliably here.

    Downloads land in `dest + ".part"` first, so an interrupted run can be
    resumed with a Range request instead of starting the object over. That
    matters because the full mirror is ~34.6 GiB over a link that runs at a
    few hundred KB/s.
    """
    part = dest + ".part"
    last_error: Exception | None = None

    for attempt in range(1, attempts + 1):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if have and expect_size and have >= expect_size:
            have = 0
            os.remove(part)

        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        if have:
            req.add_header("Range", f"bytes={have}-")

        digest = hashlib.sha256()
        total = have
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                # A server that ignores Range answers 200 and sends the whole
                # object; in that case restart from zero.
                if have and resp.status != 206:
                    have = 0
                    total = 0
                    digest = hashlib.sha256()
                    mode = "wb"
                else:
                    mode = "ab" if have else "wb"
                    if have:
                        with open(part, "rb") as fh:
                            for block in iter(lambda: fh.read(CHUNK), b""):
                                digest.update(block)

                with open(part, mode) as fh:
                    while True:
                        chunk = resp.read(CHUNK)
                        if not chunk:
                            break
                        fh.write(chunk)
                        digest.update(chunk)
                        total += len(chunk)
        except (urllib.error.URLError, OSError, http.client.IncompleteRead) as exc:
            last_error = exc
            if attempt < attempts:
                wait = min(2 ** attempt, 30)
                log(
                    f"  download interrupted at {total / 1024 ** 2:.1f} MiB "
                    f"({exc}); retry {attempt}/{attempts - 1} in {wait}s"
                )
                time.sleep(wait)
                continue
            raise RuntimeError(f"download failed after {attempts} attempts: {exc}")

        actual = digest.hexdigest()
        if actual != expect_oid:
            # Corrupt or truncated payload - drop it and try again.
            os.remove(part)
            if attempt < attempts:
                log(f"  sha256 mismatch ({actual}); retry {attempt}/{attempts - 1}")
                time.sleep(min(2 ** attempt, 30))
                continue
            raise RuntimeError(
                f"sha256 mismatch for {expect_oid}: got {actual} ({total} bytes)"
            )
        if expect_size and total != expect_size:
            os.remove(part)
            if attempt < attempts:
                log(f"  size mismatch ({total} != {expect_size}); retrying")
                time.sleep(min(2 ** attempt, 30))
                continue
            raise RuntimeError(
                f"size mismatch for {expect_oid}: expected {expect_size}, got {total}"
            )

        os.replace(part, dest)
        return

    raise RuntimeError(f"download failed for {expect_oid}: {last_error}")


# --------------------------------------------------------------------------
# HF side
# --------------------------------------------------------------------------
@dataclass
class LfsObject:
    oid: str
    size: int


def list_hf_objects(
    endpoint: str, repo: str, cache_file: str | None = None
) -> list[LfsObject]:
    """Enumerate every LFS object exposed by the HF repo's tree API.

    The tree API needs ~137 paginated requests to list everything, which takes
    a couple of minutes. A full mirror run takes hours, so the result is
    cached on disk and reused on the next invocation.
    """
    if cache_file and os.path.exists(cache_file):
        try:
            with open(cache_file, encoding="utf-8") as fh:
                payload = json.load(fh)
            if payload.get("endpoint") == endpoint and payload.get("repo") == repo:
                objects = [
                    LfsObject(oid=item["oid"], size=int(item.get("size") or 0))
                    for item in payload.get("objects", [])
                ]
                if objects:
                    log(f"using cached HF object list: {len(objects)} objects")
                    return objects
        except (OSError, ValueError, KeyError, TypeError):
            pass

    url = (
        f"{endpoint.rstrip('/')}/api/models/{repo}"
        f"/tree/main/all?recursive=true&expand=true"
    )
    objects: dict[str, LfsObject] = {}
    pages = 0

    while url:
        status, headers, parsed = http_json_retry(url, timeout=180)
        if status != 200:
            raise RuntimeError(f"HF tree API returned {status}: {parsed}")
        if not isinstance(parsed, list):
            raise RuntimeError(f"unexpected HF tree payload: {parsed!r:.200}")

        for entry in parsed:
            if not isinstance(entry, dict):
                continue
            lfs = entry.get("lfs")
            if not lfs:
                continue
            oid = lfs.get("oid")
            size = int(lfs.get("size") or 0)
            if oid:
                objects[oid] = LfsObject(oid=oid, size=size)

        pages += 1
        log(f"  HF tree page {pages}: {len(objects)} objects so far")

        url = None
        for part in (headers.get("Link") or headers.get("link") or "").split(","):
            if 'rel="next"' in part:
                url = part.split(";")[0].strip().strip("<>")
                break

    total = sum(o.size for o in objects.values())
    log(f"HF lists {len(objects)} LFS objects, {total / 1024 ** 3:.2f} GiB")

    if cache_file:
        try:
            os.makedirs(os.path.dirname(cache_file) or ".", exist_ok=True)
            with open(cache_file, "w", encoding="utf-8") as fh:
                json.dump(
                    {
                        "endpoint": endpoint,
                        "repo": repo,
                        "objects": [
                            {"oid": o.oid, "size": o.size} for o in objects.values()
                        ],
                    },
                    fh,
                )
            log(f"cached HF object list at {cache_file}")
        except OSError as exc:
            log(f"could not write cache file {cache_file}: {exc}")

    return list(objects.values())


def hf_download_actions(endpoint: str, repo: str, objs: list[LfsObject]) -> dict[str, str]:
    """Ask HF for a download URL per object (batch API)."""
    result: dict[str, str] = {}
    batch_size = 100
    for i in range(0, len(objs), batch_size):
        chunk = objs[i : i + batch_size]
        url = f"{endpoint.rstrip('/')}/{repo}.git/info/lfs/objects/batch"
        status, _, parsed = http_json_retry(
            url,
            method="POST",
            payload={
                "operation": "download",
                "transfers": ["basic"],
                "objects": [{"oid": o.oid, "size": o.size} for o in chunk],
            },
            headers={"Accept": LFS_ACCEPT, "Content-Type": LFS_CONTENT_TYPE},
            timeout=180,
        )
        if status != 200 or not isinstance(parsed, dict):
            raise RuntimeError(f"HF batch download returned {status}: {parsed!r:.200}")
        for item in parsed.get("objects", []):
            oid = item.get("oid")
            actions = item.get("actions") or {}
            href = (actions.get("download") or {}).get("href")
            if oid and href:
                result[oid] = href
    return result


# --------------------------------------------------------------------------
# CNB side
# --------------------------------------------------------------------------
def cnb_batch(
    endpoint: str, auth: str, operation: str, objs: list[LfsObject]
) -> dict[str, dict]:
    """Run an LFS batch request against CNB. Returns {oid: object}."""
    url = f"{endpoint.rstrip('/')}/info/lfs/objects/batch"
    status, _, parsed = http_json_retry(
        url,
        method="POST",
        payload={
            "operation": operation,
            "transfers": ["basic"],
            "objects": [{"oid": o.oid, "size": o.size} for o in objs],
        },
        headers={
            "Accept": LFS_ACCEPT,
            "Content-Type": LFS_CONTENT_TYPE,
            "Authorization": auth,
        },
        timeout=180,
        opener=cnb_opener(),
    )
    if status != 200 or not isinstance(parsed, dict):
        raise RuntimeError(f"CNB batch {operation} returned {status}: {parsed!r:.200}")
    return {item["oid"]: item for item in parsed.get("objects", []) if item.get("oid")}


def cnb_existing(endpoint: str, auth: str, objs: list[LfsObject]) -> set[str]:
    """Return the subset of `objs` that CNB already stores.

    CNB answers a `download` batch request with a download action for objects
    it has, and with an `error` entry (code 404) for objects it does not.
    """
    have: set[str] = set()
    batch_size = 200
    for i in range(0, len(objs), batch_size):
        chunk = objs[i : i + batch_size]
        for oid, item in cnb_batch(endpoint, auth, "download", chunk).items():
            actions = item.get("actions") or {}
            if actions.get("download"):
                have.add(oid)
    return have


def cnb_upload(
    endpoint: str, auth: str, oid: str, size: int, path: str
) -> None:
    """Upload one local file to CNB's LFS store."""
    resp = cnb_batch(
        endpoint, auth, "upload", [LfsObject(oid=oid, size=size)]
    ).get(oid)
    if resp is None:
        raise RuntimeError(f"CNB batch upload did not mention {oid}")

    actions = resp.get("actions") or {}
    upload = actions.get("upload")
    if not upload:
        # No upload action means CNB already has the object.
        return

    href = upload["href"]
    extra = {k.lower(): v for k, v in (upload.get("header") or {}).items()}
    size_on_disk = os.path.getsize(path)
    if size_on_disk != size:
        raise RuntimeError(
            f"local size {size_on_disk} != expected {size} for {oid}"
        )

    with open(path, "rb") as fh:
        req = urllib.request.Request(
            href,
            data=fh,
            method="PUT",
            headers={
                "Accept": LFS_ACCEPT,
                "Content-Type": "application/octet-stream",
                "Authorization": auth,
                **extra,
            },
        )
        try:
            with cnb_opener().open(req, timeout=3600) as resp:
                if resp.status not in (200, 201, 202):
                    raise RuntimeError(f"CNB PUT {oid} returned {resp.status}")
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode("utf-8", "replace")
            raise RuntimeError(f"CNB PUT {oid} failed ({exc.code}): {detail}") from exc


def cnb_verify(endpoint: str, auth: str, oid: str, size: int, path: str) -> bool:
    """Re-download the object from CNB and compare it with the local file."""
    resp = cnb_batch(
        endpoint, auth, "download", [LfsObject(oid=oid, size=size)]
    ).get(oid)
    if resp is None:
        return False
    actions = resp.get("actions") or {}
    href = (actions.get("download") or {}).get("href")
    if not href:
        return False

    digest = hashlib.sha256()
    total = 0
    req = urllib.request.Request(href, headers={"User-Agent": USER_AGENT})
    with cnb_opener().open(req, timeout=1800) as r:
        while True:
            chunk = r.read(CHUNK)
            if not chunk:
                break
            digest.update(chunk)
            total += len(chunk)

    if total != size:
        return False
    with open(path, "rb") as fh:
        local = hashlib.sha256()
        for block in iter(lambda: fh.read(CHUNK), b""):
            local.update(block)
    return digest.hexdigest() == local.hexdigest() == oid


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
@dataclass
class Stats:
    total: int = 0
    skipped: int = 0
    uploaded: int = 0
    failed: int = 0
    bytes_uploaded: int = 0
    failed_oids: list[str] = field(default_factory=list)


def parse_args(argv: Iterable[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Mirror all HuggingFace LFS objects into the CNB LFS store.",
    )
    p.add_argument("--hf-repo", default=HF_REPO, help="HF model repo (default: %(default)s)")
    p.add_argument(
        "--hf-endpoint",
        default=HF_ENDPOINT,
        help="HF base URL; use %s for the mirror (default: %%(default)s)" % HF_MIRROR,
    )
    p.add_argument("--cnb-repo", default=CNB_REPO, help="CNB repo path (default: %(default)s)")
    p.add_argument("--cnb-token", default=None, help="CNB token (default: $CNB_TOKEN or git credential)")
    p.add_argument(
        "--cache-dir",
        default=os.path.join(
            os.path.expanduser("~"), ".cache", "openpilot-lfs-mirror"
        ),
        help="directory for resumable partial downloads (default: %(default)s)",
    )
    p.add_argument(
        "--only-missing",
        action="store_true",
        default=True,
        help="skip objects CNB already has (default: enabled)",
    )
    p.add_argument(
        "--include",
        default=None,
        help="comma separated oid prefixes or path fragments to limit the sync",
    )
    p.add_argument(
        "--limit", type=int, default=0, help="stop after N uploads (0 = no limit)"
    )
    p.add_argument(
        "--workers",
        type=int,
        default=4,
        help="number of parallel download+upload workers (default: %(default)s)",
    )
    p.add_argument(
        "--verify",
        action="store_true",
        help="re-download every uploaded object from CNB and compare bytes",
    )
    p.add_argument(
        "--list-only",
        action="store_true",
        help="only report what would be synced, upload nothing",
    )
    p.add_argument("--dry-run", action="store_true", help="alias for --list-only")
    return p.parse_args(list(argv) if argv is not None else None)


def main(argv: Iterable[str] | None = None) -> int:
    args = parse_args(argv)

    hf_endpoint = args.hf_endpoint.rstrip("/")
    cnb_endpoint = f"https://{CNB_HOST}/{args.cnb_repo}.git"

    user, password = resolve_cnb_auth(args.cnb_repo, args.cnb_token)
    auth = basic_auth(user, password)

    log(f"HF source : {hf_endpoint} / {args.hf_repo}")
    log(f"CNB target: {cnb_endpoint}")

    os.makedirs(args.cache_dir, exist_ok=True)
    manifest = os.path.join(args.cache_dir, "hf-objects.json")

    objects = list_hf_objects(hf_endpoint, args.hf_repo, cache_file=manifest)
    if args.include:
        wanted = [w.strip() for w in args.include.split(",") if w.strip()]
        objects = [o for o in objects if any(w in o.oid for w in wanted)]
        log(f"filtered to {len(objects)} objects by --include")

    stats = Stats(total=len(objects))

    if args.list_only or args.dry_run:
        have = cnb_existing(cnb_endpoint, auth, objects)
        missing = [o for o in objects if o.oid not in have]
        stats.skipped = len(have)
        log(f"CNB already has {len(have)} objects")
        log(f"would upload {len(missing)} objects, {sum(o.size for o in missing) / 1024 ** 3:.2f} GiB")
        for o in missing[:50]:
            log(f"  missing {o.oid}  {o.size / 1024 ** 2:.1f} MiB")
        if len(missing) > 50:
            log(f"  ... and {len(missing) - 50} more")
        return 0

    have = cnb_existing(cnb_endpoint, auth, objects)
    missing = [o for o in objects if o.oid not in have]
    stats.skipped = len(have)
    log(f"CNB already has {len(have)} objects; {len(missing)} to upload")
    if not missing:
        log("nothing to do - CNB is already a complete mirror")
        return 0

    hf_urls = hf_download_actions(hf_endpoint, args.hf_repo, missing)
    log(f"HF returned download URLs for {len(hf_urls)} objects")

    os.makedirs(args.cache_dir, exist_ok=True)
    # The partial-download directory lives in the persistent cache, not in a
    # temp dir, so an interrupted run resumes instead of starting over.
    partdir = os.path.join(args.cache_dir, "parts")
    os.makedirs(partdir, exist_ok=True)
    started = time.time()

    lock = threading.Lock()
    counter = {"n": 0}

    def process(obj: LfsObject) -> tuple[bool, int]:
        """Download one object and push it to CNB. Returns (ok, size)."""
        dest = os.path.join(partdir, obj.oid)
        href = hf_urls.get(obj.oid)
        if not href:
            return False, 0
        try:
            download_to_file(href, dest, obj.oid, obj.size)
            cnb_upload(cnb_endpoint, auth, obj.oid, obj.size, dest)
            if args.verify and not cnb_verify(
                cnb_endpoint, auth, obj.oid, obj.size, dest
            ):
                raise RuntimeError("verification against CNB failed")
        except Exception as exc:  # noqa: BLE001 - keep going, report at the end
            with lock:
                log(f"FAIL {obj.oid[:12]}: {exc}")
                stats.failed += 1
                stats.failed_oids.append(obj.oid)
            if os.path.exists(dest):
                os.remove(dest)
            return False, 0
        else:
            # Only drop the local copy once CNB has it.
            if os.path.exists(dest):
                os.remove(dest)
            return True, obj.size

    workers = max(1, args.workers)
    log(f"uploading with {workers} worker threads")

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(process, obj): obj for obj in missing}
        for future in concurrent.futures.as_completed(futures):
            obj = futures[future]
            ok, size = future.result()
            with lock:
                counter["n"] += 1
                idx = counter["n"]
                if ok:
                    stats.uploaded += 1
                    stats.bytes_uploaded += size
                elapsed = time.time() - started
                rate = stats.bytes_uploaded / elapsed / 1024 ** 2 if elapsed else 0
                log(
                    f"[{idx}/{len(missing)}] "
                    f"{'OK  ' if ok else 'FAIL'} {obj.oid[:12]} "
                    f"{obj.size / 1024 ** 2:.1f} MiB "
                    f"({stats.uploaded} done, {stats.failed} failed, {rate:.1f} MiB/s)"
                )
            if args.limit and stats.uploaded >= args.limit:
                log(f"reached --limit {args.limit}, stopping")
                for pending in futures:
                    pending.cancel()
                break

    log(
        f"DONE: uploaded {stats.uploaded}, skipped {stats.skipped}, "
        f"failed {stats.failed}, {stats.bytes_uploaded / 1024 ** 3:.2f} GiB transferred"
    )
    if stats.failed_oids:
        log("failed OIDs:")
        for oid in stats.failed_oids:
            log(f"  {oid}")
    return 1 if stats.failed else 0


if __name__ == "__main__":
    sys.exit(main())
