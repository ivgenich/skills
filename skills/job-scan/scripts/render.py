"""render - the plain-text daily digest and the tracker's `runs` documents.

Pure functions over plain dicts; store/jobscan gather the data. The digest has a hard line budget
(25 by default): when everything does not fit, already-sent lines go first, then look one-liners,
then strong entries, and each section header says how many it holds and how many are shown.

Two digests (contract v1.2 #5, v1.3 #5):
- daily:    'Daily digest · Mon 12 Oct · 2 + 4'. Strong, Worth a look, ALREADY SENT (changes since
            the last run, at most 4 lines, then the count of applications tracked).
- lookback: 'Recent roles · last 14 days · 2 + 4'. A note line with the count, Strong and Worth a look
            from the recent jobs (each job line ends with its age, '· 3d'), ALREADY SENT (applications
            sent in the last N days, newest first, at most 6 lines).
Jobs the user already sent a CV to never appear in Strong / Worth a look; they are in ALREADY SENT.
"""

from __future__ import annotations

import json

DOW = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MON = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
SENT_CHANGE_LINES = 4
SENT_RECENT_LINES = 6
CERT_ERROR = "ssl: certificate verify failed"   # feeds.CERT_ERROR (render imports no network module)


def subject(local_dt, strong: int, look: int) -> str:
    """Neutral subject: 'Daily digest · Mon 12 Oct · 2 + 4'."""
    return "Daily digest · %s %d %s · %d + %d" % (DOW[local_dt.weekday()], local_dt.day, MON[local_dt.month - 1],
                                                  strong, look)


def lookback_subject(days: int, strong: int, look: int) -> str:
    """'Recent roles · last 14 days · 2 + 4' (contract v1.2 #5)."""
    return "Recent roles · last %d days · %d + %d" % (days, strong, look)


def lookback_note(k: int, days: int) -> str:
    if k <= 0:   # nothing listed below: never "top ones below" (a "Still to score" line may follow)
        return "No scored role posted in the last %d days matches your filters yet." % days
    if k == 1:
        return "1 role posted in the last %d days matches your filters; it is below and on the tracker." % days
    return "%d roles posted in the last %d days match your filters; top ones below, all on the tracker." % (k, days)


def _one_line(s, n: int = 140) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def _place(j: dict) -> str:
    where = j.get("city") or j.get("location") or "location n/a"
    wp = j.get("workplace")
    return "%s, %s" % (where, wp) if wp and wp != "unknown" else where


def _link(j: dict) -> str:
    links = j.get("links") or []
    return links[0]["url"] if links else ""


def _age(j: dict) -> str:
    a = j.get("age_days")
    return " · %dd" % max(0, int(a)) if isinstance(a, (int, float)) else ""


def _noad(j: dict) -> str:
    """v1.13: ' · no ad' when the job has no stored ad (has_ad false, or the older no_jd flag)."""
    has = j.get("has_ad")
    missing = (has is False) if isinstance(has, bool) else ("no_jd" in (j.get("flags") or []))
    return " · no ad" if missing else ""


def now_checked_line(c: dict) -> str:
    """v1.13: 'Now checked: 3 you saw before — Backend Team Lead @ Acme, 78'."""
    return "Now checked: %d you saw before — %s @ %s, %s" % (
        int(c.get("count") or 0), _one_line(c.get("title"), 60), _one_line(c.get("company"), 40), c.get("fit"))


def strong_lines(j: dict, age: bool = False) -> list:
    head = "%s · %s — %s · %s" % (j.get("fit"), _one_line(j.get("title"), 70), _one_line(j.get("company"), 40),
                                  _place(j))
    if j.get("applied_before"):
        head += " · applied before"
    head += _noad(j)
    if age:
        head += _age(j)
    detail = "   Match: %s | Gap: %s" % (_one_line(j.get("match") or "-", 90), _one_line(j.get("gap") or "-", 90))
    link = _link(j)
    if link:
        detail += " | " + link
    return [head, detail]


def look_line(j: dict, age: bool = False) -> str:
    s = "%s · %s — %s · %s" % (j.get("fit"), _one_line(j.get("title"), 60), _one_line(j.get("company"), 40),
                               _place(j))
    if j.get("applied_before"):
        s += " · applied before"
    s += _noad(j)
    link = _link(j)
    s += (" · " + link if link else "")
    return s + (_age(j) if age else "")


def pipeline_line(p: dict) -> str:
    who = _one_line(p.get("company"), 40)
    if p.get("role"):
        who += " — " + _one_line(p["role"], 60)
    return "%s: %s" % (who, p.get("status"))


def sent_line(p: dict) -> str:
    """'Company — Role · 12 Mar · status' (no role: 'Company · 12 Mar · status')."""
    who = _one_line(p.get("company"), 40)
    if p.get("role"):
        who += " — " + _one_line(p["role"], 60)
    day = p.get("day")
    return "%s%s · %s" % (who, " · " + day if day else "", p.get("status") or "")


def sources_line(src: dict) -> str:
    parts = []
    total = src.get("boards_total") or 0
    if total:
        parts.append("%d/%d boards ok" % (src.get("boards_ok") or 0, total))
    failed = src.get("failed") or []
    cert = [f for f in failed if f.get("error") == CERT_ERROR]
    if cert:   # one line naming the fix, not N identical board errors (feeds.CERT_FIX)
        failed = [f for f in failed if f.get("error") != CERT_ERROR]
        parts.append("HTTPS certificate check failed for %d board%s: on a python.org Python run "
                     "Install Certificates.command, or use /usr/bin/python3" % (len(cert), "" if len(cert) == 1 else "s"))
    if failed:
        names = ["%s (%s%s)" % (f.get("company"), f.get("error") or "error",
                                ", %d runs" % f["streak"] if (f.get("streak") or 0) > 1 else "") for f in failed[:4]]
        more = " +%d more" % (len(failed) - 4) if len(failed) > 4 else ""
        parts.append("failing: " + ", ".join(names) + more)
    al = src.get("alerts")
    if al is not None:
        parts.append("LinkedIn alerts: %d jobs from %d emails" % (al.get("jobs", 0), al.get("emails", 0)))
    for note in src.get("notes") or []:
        parts.append(_one_line(note, 80))
    return "Sources: " + (" · ".join(parts) if parts else "no source ran this time")


def _sent_lines(sent: dict, shown: list) -> list:
    """The ALREADY SENT section (contract v1.3 #5)."""
    items = list(sent.get("items") or [])
    total = int(sent.get("total") or 0)
    recent = sent.get("mode") == "recent"
    days = sent.get("days")
    if not items:
        if recent:
            return ["ALREADY SENT · none in the last %s days · %d applications tracked" % (days, total)]
        if not total:
            return []
        return ["ALREADY SENT · no changes since the last run · %d applications tracked" % total]
    if recent:
        head = "ALREADY SENT · %d sent in the last %s days (%d tracked)" % (len(items), days, total)
    else:
        head = "ALREADY SENT · %d change%s since the last run" % (len(items), "" if len(items) == 1 else "s")
    if len(shown) < len(items):
        head += " — %d shown, all on the tracker" % len(shown)
    out = [head] + [sent_line(p) for p in shown]
    if not recent:
        out.append("%d applications tracked in total." % total)
    return out


def render_digest(data: dict, max_lines: int = 25, max_strong: int = 8, max_look: int = 5) -> dict:
    lookback = data.get("mode") == "lookback"
    days = int(data.get("days") or 0)
    strong = list(data.get("strong") or [])
    look = list(data.get("look") or [])
    sent = data.get("sent")
    sent = sent if isinstance(sent, dict) else None
    pipe = [] if sent is not None else list(data.get("pipeline") or [])   # v1.1 callers
    sent_items = list((sent or {}).get("items") or [])
    sent_cap = int((sent or {}).get("cap") or (SENT_RECENT_LINES if (sent or {}).get("mode") == "recent"
                                               else SENT_CHANGE_LINES))
    head = ([lookback_note(int(data.get("k") or 0), days)] + [_one_line(n, 160) for n in data.get("after_head") or []]
            if lookback else [])
    notes = [_one_line(n, 160) for n in data.get("notes") or []]
    # v1.13: "Now checked: K you saw before — …" after the job lists (daily digest only).
    chk = [now_checked_line(data["checked"])] if isinstance(data.get("checked"), dict) and \
        data["checked"].get("count") else []
    # v1.13: one-line notices just before "Sources:" (Missed / Waiting on mail / Board candidates);
    # within the budget they give way only after every job list is spent, the last line first.
    pre = [_one_line(n, 160) for n in data.get("pre_sources") or []]
    fixed_tail = [sources_line(data.get("sources") or {})]
    if data.get("tracker_url"):
        fixed_tail.append("Tracker: " + data["tracker_url"])

    s_show, l_show, p_show, x_show = strong[:max_strong], look[:max_look], pipe[:], sent_items[:sent_cap]

    def total():
        n = len(head) + len(notes) + len(pre) + len(fixed_tail)
        n += (1 + 2 * len(s_show)) if strong else 0
        n += (1 + len(l_show)) if look else 0
        n += (1 + len(p_show)) if pipe else 0
        n += len(_sent_lines(sent, x_show)) if sent is not None else 0
        n += 0 if (strong or look) else 1
        n += len(chk)
        return n

    # ALREADY SENT is what the user asked for: it keeps up to 4 lines until the other lists are at their floors.
    sent_floor = min(4, len(x_show))
    while total() > max_lines:
        if len(x_show) > sent_floor:
            x_show.pop()
        elif len(p_show) > 2:
            p_show.pop()
        elif len(l_show) > 2:
            l_show.pop()
        elif chk:
            chk.pop()
        elif len(s_show) > 3:
            s_show.pop()
        elif len(x_show) > 2:
            x_show.pop()
        elif x_show:
            x_show.pop()
        elif p_show:
            p_show.pop()
        elif l_show:
            l_show.pop()
        elif s_show:
            s_show.pop()
        elif pre:
            pre.pop()
        elif notes:
            notes.pop()
        else:
            break

    def header(name, items, shown):
        h = "%s (%d)" % (name, len(items))
        if len(shown) < len(items):
            h += " — %d shown, the rest are in the tracker" % len(shown)
        return h

    lines = list(notes) + head
    if strong:
        lines.append(header("Strong", strong, s_show))
        for j in s_show:
            lines.extend(strong_lines(j, age=True))     # v1.13: the posting age in the daily digest too
    if look:
        lines.append(header("Worth a look", look, l_show))
        lines.extend(look_line(j, age=True) for j in l_show)
    if not strong and not look:
        lines.append("No strong or worth-a-look roles posted in the last %d days." % days if lookback
                     else "No new strong or worth-a-look roles today.")
    lines.extend(chk)
    if pipe:
        lines.append(header("Pipeline", pipe, p_show))
        lines.extend(pipeline_line(p) for p in p_show)
    if sent is not None:
        lines.extend(_sent_lines(sent, x_show))
    lines.extend(pre)
    lines.extend(fixed_tail)
    lines = lines[:max_lines]
    subj = lookback_subject(days, len(strong), len(look)) if lookback else subject(data["date"], len(strong), len(look))
    return {
        "subject": subj,
        "body": "\n".join(lines) + "\n",
        "counts": {"strong": len(strong), "look": len(look), "pipeline": len(pipe),
                   "shown_strong": len(s_show), "shown_look": len(l_show), "shown_pipeline": len(p_show),
                   "sent": len(sent_items), "shown_sent": len(x_show),
                   "applications": int((sent or {}).get("total") or 0),
                   "lines": len(lines), "backlog": data.get("backlog", 0),
                   "failed_sources": len((data.get("sources") or {}).get("failed") or []),
                   "mode": "lookback" if lookback else "daily", "recent": int(data.get("k") or 0) if lookback else 0},
        "job_keys": [j["job_key"] for j in strong + look if j.get("job_key")],
    }


def _size(obj) -> int:
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


doc_size = _size

# Measured in place of `seq` and `counts.jobs`, which are only known later: the real values are
# never wider, so a doc measured within the cap stays within it once they are filled in.
_SEQ_PLACEHOLDER = 10 ** 12 - 1
_JOBS_PLACEHOLDER = 10 ** 6 - 1


def chunk_docs(base: dict, rows: list, closed: list, max_bytes: int = 200000) -> list:
    """Split rows into `runs` documents of at most max_bytes each (compact JSON, UTF-8).
    `closed` rides in the first document(s), `health` in every one. Returns [doc] (seq unset)."""
    def fresh(closed_part=()) -> dict:
        d = dict(base)
        d["seq"] = _SEQ_PLACEHOLDER
        d["jobs"] = []
        d["closed"] = list(closed_part)
        d["counts"] = dict(base.get("counts") or {}, jobs=_JOBS_PLACEHOLDER, closed=len(d["closed"]))
        return d

    # Closed keys first: split them so that each part fits with room to spare.
    empty = _size(fresh())
    per_key = max((_size(k) + 1 for k in closed), default=20)
    room = max(1, (max_bytes - empty - 64) // per_key)
    parts = [closed[i:i + room] for i in range(0, len(closed), room)] or [[]]
    docs = [fresh(part) for part in parts]

    cur = docs[-1]
    size = _size(cur)
    for r in rows:
        rs = _size(r) + 1
        if cur["jobs"] and size + rs > max_bytes:
            cur = fresh()
            docs.append(cur)
            size = _size(cur)
        if size + rs > max_bytes:
            # A single oversized row: drop its free-text fields rather than break the cap.
            r = dict(r, why="", match="", gap="", links=(r.get("links") or [])[:1])
            rs = _size(r) + 1
        cur["jobs"].append(r)
        size += rs
    for d in docs:
        d["seq"] = base.get("seq", 0)
        d["counts"] = dict(base.get("counts") or {}, jobs=len(d["jobs"]), closed=len(d["closed"]))
    return docs
