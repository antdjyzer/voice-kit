"""Shared voice admission, routing classification, and read-only result lookup."""
import re
import sqlite3
import time
import uuid
from contextlib import closing

ACTION_WORDS = r'\b(?:add|amend|archive|book|brighten|buy|cancel|change|clear|close|complete|create|delete|dim|disable|edit|email|enable|execute|finish|forward|grant|install|lock|mark|message|move|mute|open|order|pay|play|post|publish|reboot|remember|remind|remove|rename|repeat|reply|reschedule|reset|restart|restore|run|save|schedule|send|set|start|stop|switch|text|toggle|turn|unlock|unmute|update|upgrade|write)\b'


def request_text(latest):
    """Normalize address/filler only; retain every substantive request word."""
    text = latest.casefold().replace('’', "'")
    # Provider non-speech annotations can lack their closing bracket. Do not
    # remove arbitrary bracketed words that might contain an actual command.
    text = re.sub(r'\[(?:sigh|mh|uh|um|breath|laugh|laughter)\s*\]?', ' ', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return re.sub(r'^(?:(?:(?:hey|hi)[, ]+)?(?:henry|jarvis)[, .!?]*|(?:hey|hi|uh|um|well)[, ]+|please |and |also )+', '', text).strip()


def has_action_words(text):
    return bool(re.search(ACTION_WORDS, text) or re.search(r'\b(?:and|then) (?:please )?do\b', text))


def local_request_kind(latest):
    """Narrow non-backend intents, not an authorization/semantic classifier.

    Provider handoffs are fallible too. Known conversation/status/unfinished
    fragments should not occupy an action worker. Unknown complete requests
    still go to Henry; a mixed status + mutation never becomes local.
    """
    text = request_text(latest).strip(' .!?')
    status_target = r"(?:it|(?:that|this)(?: request| question| job| result)?|both(?: requests| questions)?|(?:those|these)(?: (?:two|three))?(?: requests?| questions?| jobs?| results?)?)"
    status = (
        rf"are you (?:still )?(?:working|waiting|checking|done)(?: (?:on|with|for) {status_target})?",
        rf"(?:what's|what is|how is) (?:the |your )?progress(?: (?:on|with) {status_target})?",
        rf"(?:how are you getting on|where are you at)(?: with {status_target})?",
        r"is (?:that|it|this) (?:done|ready|finished)(?: yet)?",
        rf"any (?:news|updates?)(?: (?:on|about|with) {status_target})?",
        rf"(?:what's|what is) (?:taking so long|happening with {status_target})",
        r"have you (?:done|finished) (?:that|this|it)(?: yet)?",
    )
    if any(re.fullmatch(pattern, text) for pattern in status):return 'status'
    # Speech control is not permission to cancel an admitted action. Arbitrary
    # mixed requests intentionally fall back to the ordinary serialized lane.
    if re.fullmatch(r"stop (?:counting|talking|speaking)(?:[., ]+(?:and )?say interruption worked)?(?:[., ]+and they're still running)?", text):return 'speech'
    if has_action_words(text):return None
    if re.fullmatch(r"(?:(?:thank you|thanks)[., ]+)?(?:that's all|that is all|goodbye|bye)", text):return 'conversation'
    if re.fullmatch(r"(?:thanks?(?: you)?(?: (?:henry|jarvis))?|thank you(?: (?:henry|jarvis))?|hello(?: there)?|hi|hey|okay|ok|yes|no|right|understood|that's right|that is right)", text):return 'conversation'
    if re.fullmatch(r"that's what you (?:have )?said(?: for a different answer)?|it's because the test is running at the same time", text):return 'conversation'
    # Treat short, incomplete recognition fragments as non-actionable.
    words = re.sub(r'[^a-z0-9\s]', ' ', text).split()
    if not words or words in (['is', 'it'], ['is', 'it', 'is', 'it'], ['what'], ['what', 'is'], ['how'], ['can', 'you']):return 'fragment'
    if len(words) == 1 and words[0] not in ('calendar','weather','homework','timetable','spellings','spelling','ttrs','continue','again','help'):
        return 'fragment'
    return None


def is_read_only_request(latest):
    """Choose a scheduling lane, NOT an authorization policy.

    Only explicit questions and narrow lookups enter the parallel lane. The
    relay also tells these workers not to change state, regardless of context.
    Unrecognized wording and requests with action verbs stay serialized.
    """
    text = request_text(latest)
    if local_request_kind(latest) or has_action_words(text):
        return False
    # Polite explicit lookups and short domain queries are still reads, not
    # action-lane jobs. Do not generalize all 'can you' requests to reads.
    text = re.sub(r'^(?:can|could|would) you (?:please )?(?=(?:check|look up|find|tell me|read|summari[sz]e)\b)', '', text)
    if re.fullmatch(r"(?:(?:student|guest)(?:'s)? )?(?:homework|spelling|spellings|ttrs|timetable|calendar|weather)(?: (?:status|progress|today|yesterday|tomorrow))?[?!.]*", text):return True
    # Do not turn "can you ..." into a read merely because it is a question.
    return bool(re.match(r"^(?:what\b|when\b|where\b|who\b|which\b|how (?:much|many|long|is|are|has|have)\b|is\b|are\b|has\b|have\b|did\b|does\b|check\b|look up\b|find\b|tell me\b|read\b|summarise\b|summarize\b)", text))


def begin(db, identity, latest, session, delegation, transcript, read_only, device='office'):
    now = time.time()
    created = db.execute("""INSERT OR IGNORE INTO jobs
        (id,latest,status,reply,created,relay_id,session_id,delegation_id,transcript,read_only,updated,device_id)
        VALUES(?,?,'queued','',?,?,?,?,?,?,?,?)""",
        (identity,latest,now,str(uuid.uuid4()),session,delegation,transcript,int(read_only),now,device)).rowcount == 1
    if created and session and re.match(r"^(?:sorry[, ]+)?(?:i meant|correction[:,])\s+", latest.strip(), re.I):
        # Only explicitly replace the immediately preceding unsent request in
        # this conversation. A claimed request must retain its original receipt.
        previous = db.execute("""SELECT id FROM jobs WHERE session_id=? AND device_id=? AND id!=?
                                 ORDER BY rowid DESC LIMIT 1""", (session,device,identity)).fetchone()
        if previous:
            db.execute("""UPDATE jobs SET status='failed',delivery='quarantined',updated=?,
                          reply='Replaced by your correction before execution.'
                          WHERE id=? AND execution='relay' AND status='queued' AND worker IS NULL""",
                       (now,previous[0]))
    return created



def recent_progress(row):
    if row['status'] != 'waiting' or not row['progress_at'] or not 0 <= time.time() - row['progress_at'] <= 60:
        return None
    done, total = row['progress_done'], row['progress_total']
    if isinstance(done, int) and isinstance(total, int) and 0 < done < total <= 9999:
        return {'done': done, 'total': total}
    return None


def lookup(path, identity, device):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        # The Bridge can be upgraded before the writer migrates the ledger.
        fields = ['id', 'relay_id', 'status', 'reply']
        progress = ['progress_at', 'progress_done', 'progress_total']
        columns = {r[1] for r in db.execute('PRAGMA table_info(jobs)')}
        if not columns.issuperset(progress):
            progress = []
        row = db.execute(f"SELECT {','.join(fields + progress)} FROM jobs WHERE id=? AND device_id=?",
                         (identity, device)).fetchone()
        if not row:
            return None
        receipt = {key: row[key] for key in fields}
        if progress and (counts := recent_progress(row)):
            receipt['progress'] = counts
        return receipt
