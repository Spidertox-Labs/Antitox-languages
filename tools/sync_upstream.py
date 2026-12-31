#!/usr/bin/env python3
"""
Syncs community language packs from a configured upstream directory into languages/<code>/<id>.json,
remapping keys and brand strings to match this repository's en.json while keeping contributor credits.

All upstream-specific identifiers are supplied via environment variables:
  UPSTREAM_DIR        path to the checked-out upstream language repository
  UPSTREAM_RULES_JSON JSON object describing key/text remapping and filtered handles
  SKIP_PACKS          comma-separated pack relative paths to skip (under languages/)
"""
import hashlib
import json
import os
import re
import sys
from collections import OrderedDict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGLISH = os.path.join(ROOT, "en.json")
LANGUAGES = os.path.join(ROOT, "languages")
SCHEMA_URL = "https://raw.githubusercontent.com/Spidertox-Labs/Antitox-languages/HEAD/schema/intelli-language.schema.json"
FORMAT = "intelli-language"
PLURAL_FORMS = ["zero", "one", "two", "few", "many", "other"]
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def java_hash(s: str) -> str:
    h = 0
    b = s.encode("utf-16-be")
    for i in range(0, len(b), 2):
        h = (31 * h + ((b[i] << 8) | b[i + 1])) & 0xFFFFFFFF
    return format(h, "x")


def text_hash(v) -> str:
    if isinstance(v, dict):
        return java_hash("\u0000".join(str(v.get(f, "")) for f in PLURAL_FORMS))
    return java_hash(str(v))


def placeholders(v) -> set:
    texts = v.values() if isinstance(v, dict) else [v]
    return {m for t in texts for m in PLACEHOLDER.findall(str(t))}


def make_text_cleaner(rules: dict):
    shields = list(rules.get("shield_tokens", []))
    repls = list(rules.get("text_replace", []))
    intelli_re = re.compile(r"(?<![A-Za-z0-9_./@-])Intelli(?!(?:[A-Za-z0-9_-]|\.[A-Za-z0-9_]))")

    def clean(text: str) -> str:
        tokens = {}
        for i, tok in enumerate(shields):
            if tok in text:
                key = f"__LANG_SHIELD_{i}__"
                tokens[key] = tok
                text = text.replace(tok, key)
        for old, new in repls:
            if old in text:
                text = text.replace(old, new)
        text = intelli_re.sub("Antitox Code", text)
        for key, tok in tokens.items():
            text = text.replace(key, tok)
        return text

    return clean


def make_key_mapper(our_keys: set, rules: dict):
    key_repls = list(rules.get("key_replace", []))

    def map_key(k: str):
        if k in our_keys:
            return k
        nk = k
        for old, new in key_repls:
            nk = nk.replace(old, new)
        if nk in our_keys:
            return nk
        # Try case-insensitive fallback only for exact single-word prefix swaps
        return None

    return map_key


def clean_value(v, cleaner):
    if isinstance(v, dict):
        return OrderedDict((f, cleaner(str(t))) for f, t in v.items() if f in PLURAL_FORMS)
    if isinstance(v, str):
        return cleaner(v)
    return v


def clean_authors(raw_authors, rules: dict):
    drop_gh = {h.lower() for h in rules.get("drop_github_handles", [])}
    rename_names = {n.lower() for n in rules.get("rename_author_names", [])}
    brand_name = rules.get("brand_author_name", "Antitox Code")
    out = []
    for a in raw_authors or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name", "")).strip()
        if not name:
            continue
        gh = str(a.get("github", "") or "").strip().lstrip("@")
        if gh.lower() in drop_gh:
            continue
        entry = OrderedDict()
        entry["name"] = brand_name if name.lower() in rename_names else name
        if gh:
            entry["github"] = gh
        if a.get("url") and str(a["url"]).startswith("https://"):
            entry["url"] = str(a["url"]).strip()
        if a.get("role"):
            entry["role"] = str(a["role"]).strip()[:40]
        out.append(entry)
    if not out:
        out.append(OrderedDict([("name", brand_name), ("role", "Community translation")]))
    return out


def merge_authors(up_authors, existing_authors):
    """Keep upstream authors and append any existing local authors not already listed."""
    out = list(up_authors)
    seen = set()
    for a in out:
        key = str(a.get("github", "")).strip().lower() or str(a.get("name", "")).strip().lower()
        if key:
            seen.add(key)
    for a in existing_authors or []:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name", "")).strip()
        if not name:
            continue
        key = str(a.get("github", "")).strip().lower() or name.lower()
        if key not in seen:
            seen.add(key)
            out.append(a)
    return out


def sync_pack(src_path: str, rel: str, english: dict, cleaner, map_key, rules: dict):
    with open(src_path, encoding="utf-8-sig") as f:
        src = json.load(f, object_pairs_hook=OrderedDict)

    dst = os.path.join(LANGUAGES, rel)
    existing = None
    if os.path.exists(dst):
        with open(dst, encoding="utf-8-sig") as f:
            existing = json.load(f, object_pairs_hook=OrderedDict)
    existing_strings = (existing or {}).get("strings") or {}
    existing_sources = (existing or {}).get("sources") or {}

    our_keys = set(english.keys())
    drop_keys = set(rules.get("drop_keys", []))
    ph_repls = list(rules.get("placeholder_replace", []))
    out_strings = OrderedDict()
    out_sources = OrderedDict()
    skipped_ph = 0
    dropped = 0
    preserved = 0
    src_sources = src.get("sources") or {}

    for k, v in (src.get("strings") or {}).items():
        mk = map_key(k)
        if mk is None or mk in drop_keys:
            dropped += 1
            continue
        if mk in out_strings and k != mk:
            continue
        en_val = english[mk]
        cv = clean_value(v, cleaner)
        if ph_repls:
            def _fp(x):
                for a, b in ph_repls:
                    x = x.replace(a, b)
                return x
            cv = OrderedDict((f, _fp(t)) for f, t in cv.items()) if isinstance(cv, dict) else _fp(cv)
        if isinstance(en_val, dict):
            if not isinstance(cv, dict) or not cv.get("other"):
                skipped_ph += 1
                continue
        else:
            if not isinstance(cv, str) or not cv:
                continue
        if placeholders(cv) - placeholders(en_val):
            skipped_ph += 1
            continue
        texts = cv.values() if isinstance(cv, dict) else [cv]
        if any(re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", t) for t in texts):
            skipped_ph += 1
            continue
        # Never regress a local translation that matches current en.json when upstream is stale/unhashed
        en_hash = text_hash(en_val)
        up_hash = str(src_sources[k]) if k in src_sources else None
        ex_hash = str(existing_sources[mk]) if mk in existing_sources else None
        if mk in existing_strings and ex_hash == en_hash and up_hash != en_hash:
            out_strings[mk] = existing_strings[mk]
            out_sources[mk] = ex_hash
            preserved += 1
            continue
        out_strings[mk] = cv
        if up_hash is not None:
            out_sources[mk] = up_hash

    # Preserve existing local translations that upstream does not have (never wipe local work)
    for mk, ex_val in existing_strings.items():
        if mk in out_strings or mk not in our_keys or mk in drop_keys:
            continue
        en_val = english[mk]
        if isinstance(en_val, dict):
            if not isinstance(ex_val, dict) or not ex_val.get("other"):
                continue
        else:
            if not isinstance(ex_val, str) or not ex_val:
                continue
        if placeholders(ex_val) - placeholders(en_val):
            continue
        out_strings[mk] = ex_val
        if mk in existing_sources:
            out_sources[mk] = str(existing_sources[mk])
        preserved += 1

    if not out_strings:
        print(f"SKIP {rel}: 0 usable strings")
        return False

    desc = cleaner(str(src.get("description", "") or "")).strip()[:600]
    if not desc and existing and existing.get("description"):
        desc = str(existing["description"]).strip()[:600]
    out = OrderedDict()
    out["$schema"] = SCHEMA_URL
    out["format"] = FORMAT
    out["format_version"] = 2
    if src.get("id"):
        out["id"] = src["id"]
    elif existing and existing.get("id"):
        out["id"] = existing["id"]
    out["code"] = src["code"]
    out["name"] = str(src["name"]).strip()
    out["native_name"] = str(src.get("native_name", "") or "").strip()
    if src.get("variant"):
        out["variant"] = str(src["variant"]).strip()[:40]
    elif existing and existing.get("variant"):
        out["variant"] = str(existing["variant"]).strip()[:40]
    out["rtl"] = bool(src.get("rtl", False))
    if desc:
        out["description"] = desc
    out["authors"] = merge_authors(clean_authors(src.get("authors"), rules), (existing or {}).get("authors"))
    if src.get("based_on"):
        out["based_on"] = str(src["based_on"]).strip()
    if src.get("app_version"):
        out["app_version"] = str(src["app_version"]).strip()
    out["strings"] = out_strings
    if out_sources:
        out["sources"] = out_sources

    os.makedirs(os.path.dirname(dst), exist_ok=True)
    rendered = json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    old = open(dst, encoding="utf-8").read() if os.path.exists(dst) else None
    if old != rendered:
        with open(dst, "w", encoding="utf-8", newline="\n") as f:
            f.write(rendered)
        print(f"UPDATED {rel}: {len(out_strings)} strings (preserved={preserved}, dropped={dropped}, skipped_invalid={skipped_ph})")
        return True
    print(f"UNCHANGED {rel}: {len(out_strings)} strings (preserved={preserved})")
    return False


def main():
    upstream_dir = os.environ.get("UPSTREAM_DIR", "").strip()
    if not upstream_dir or not os.path.isdir(os.path.join(upstream_dir, "languages")):
        sys.exit("UPSTREAM_DIR must point to a checked-out upstream language repo")
    rules = json.loads(os.environ.get("UPSTREAM_RULES_JSON", "{}"))
    skip = {x.strip().replace("\\", "/") for x in os.environ.get("SKIP_PACKS", "").split(",") if x.strip()}

    with open(ENGLISH, encoding="utf-8") as f:
        english = json.load(f, object_pairs_hook=OrderedDict)["strings"]

    cleaner = make_text_cleaner(rules)
    map_key = make_key_mapper(set(english.keys()), rules)

    up_langs = os.path.join(upstream_dir, "languages")
    changed = 0
    total = 0
    for code_dir in sorted(os.listdir(up_langs)):
        full_dir = os.path.join(up_langs, code_dir)
        if not os.path.isdir(full_dir):
            continue
        for fname in sorted(os.listdir(full_dir)):
            if not fname.endswith(".json"):
                continue
            rel = f"{code_dir}/{fname}"
            if rel in skip:
                print(f"SKIPPED (configured) {rel}")
                continue
            total += 1
            if sync_pack(os.path.join(full_dir, fname), rel, english, cleaner, map_key, rules):
                changed += 1
    print(f"SYNC_DONE: {changed}/{total} packs updated")


if __name__ == "__main__":
    main()
