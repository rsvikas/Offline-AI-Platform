#!/usr/bin/env python3
"""Downloads the all-MiniLM-L6-v2 embedding model for on-device vector search.

Fetches from the sentence-transformers/all-MiniLM-L6-v2 Hugging Face repo:
  onnx/model.onnx -> app/src/main/assets/models/model.onnx   (~86 MB, fp32)
  vocab.txt       -> app/src/main/assets/models/vocab.txt    (~232 KB)

Tries huggingface_hub first (handles redirects + Xet storage), then
requests, then plain urllib, so it runs on any machine.
"""
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "app/src/main/assets/models"
REPO = "sentence-transformers/all-MiniLM-L6-v2"
BASE = f"https://huggingface.co/{REPO}/resolve/main"
# repo path -> asset name
FILES = {
    "onnx/model.onnx": "model.onnx",
    "vocab.txt": "vocab.txt",
}

def via_huggingface_hub(repo_file, dest):
    from huggingface_hub import hf_hub_download
    cached = hf_hub_download(repo_id=REPO, filename=repo_file)
    shutil.copyfile(cached, dest)

def via_requests(repo_file, dest):
    import requests
    tmp = dest.with_name(dest.name + ".part")
    with requests.get(f"{BASE}/{repo_file}", stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            done = 0
            for chunk in r.iter_content(chunk_size=1024 * 1024):
                f.write(chunk)
                done += len(chunk)
                print(f"  {dest.name}: {done / (1024 * 1024):.1f} MB", end="\r", flush=True)
    print()
    tmp.replace(dest)

def via_urllib(repo_file, dest):
    import urllib.request
    tmp = dest.with_name(dest.name + ".part")
    with urllib.request.urlopen(f"{BASE}/{repo_file}", timeout=120) as r, open(tmp, "wb") as f:
        done = 0
        while True:
            chunk = r.read(1024 * 1024)
            if not chunk:
                break
            f.write(chunk)
            done += len(chunk)
            print(f"  {dest.name}: {done / (1024 * 1024):.1f} MB", end="\r", flush=True)
    print()
    tmp.replace(dest)

def fetch(repo_file, dest):
    errors = []
    for fetcher in (via_huggingface_hub, via_requests, via_urllib):
        try:
            fetcher(repo_file, dest)
            return
        except Exception as e:
            errors.append(f"{fetcher.__name__}: {e}")
            print(f"  {fetcher.__name__} failed: {e}")
    raise SystemExit(f"all download strategies failed for {repo_file}: {errors}")

def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for repo_file, name in FILES.items():
        dest = OUT / name
        if dest.exists():
            print(f"already present: {dest.name} ({dest.stat().st_size:,} bytes) - skipping")
            continue
        print(f"downloading {REPO}/{repo_file}")
        fetch(repo_file, dest)
        print(f"saved {dest.name}: {dest.stat().st_size:,} bytes")

    # sanity checks
    tokens = [v.strip() for v in (OUT / "vocab.txt").read_text(encoding="utf-8-sig").splitlines()]
    for special in ("[PAD]", "[UNK]", "[CLS]", "[SEP]"):
        assert special in tokens, f"vocab missing {special}"
    assert any(t.startswith("##") for t in tokens), "vocab missing '##' continuation forms"
    model = OUT / "model.onnx"
    assert model.stat().st_size > 50_000_000, "model.onnx looks truncated"
    print(f"vocab: {len(tokens)} tokens (specials + '##' continuation forms present)")
    print(f"model.onnx: {model.stat().st_size:,} bytes - looks complete")

if __name__ == "__main__":
    main()