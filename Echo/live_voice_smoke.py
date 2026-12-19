#!/usr/bin/env python3
"""Optional read-only Echo voice smoke using generated speech and the installed service."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import wave

from aiohttp import ClientSession, WSMsgType

from probe_echo_model_choice import load_cases
from verify_echo_voice_trace import read_audit, verify

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path.home() / 'Library/Application Support/Jarvis/EchoRuntime'
STATE = Path.home() / 'Library/Application Support/Jarvis/Echo'


def check_deployment(runtime: Path = RUNTIME) -> None:
    sources = [ROOT / 'Echo/adapter.py', ROOT / 'Shared/calendar_today.py',
               *(ROOT / 'Shared/readers/calendar').iterdir(),
               *(p for p in (ROOT / 'Shared/voice').rglob('*') if p.suffix in {'.md', '.py', '.json'})]
    for source in sources:
        if not source.is_file():
            continue
        relative = (Path(source.name) if source.name in ('adapter.py', 'calendar_today.py')
                    else source.relative_to(ROOT / 'Shared'))
        installed = runtime / (source.relative_to(ROOT) if (runtime / 'Echo/adapter.py').is_file() else relative)
        if not installed.is_file() or hashlib.sha256(source.read_bytes()).digest() != hashlib.sha256(installed.read_bytes()).digest():
            raise RuntimeError(f'Installed Echo source differs from checkout: {relative}')


def synthesize(utterance: str, directory: Path) -> bytes:
    speech = directory / 'speech.aiff'
    wav_path = directory / 'speech.wav'
    subprocess.run(['/usr/bin/say', '-v', 'Daniel (English (UK))', '-o',
                    str(speech), utterance], check=True, capture_output=True)
    subprocess.run(['/opt/homebrew/bin/ffmpeg', '-y', '-loglevel', 'error', '-i',
                    str(speech), '-ar', '16000', '-ac', '1', '-sample_fmt',
                    's16', str(wav_path)], check=True, capture_output=True)
    with wave.open(str(wav_path), 'rb') as wav:
        if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (1, 2, 16000):
            raise RuntimeError('Synthetic speech is not mono 16-bit 16 kHz PCM')
        return wav.readframes(wav.getnframes())


def direct_read_has_no_job(state: Path, session_id: str) -> bool:
    database = state / 'delegations.sqlite3'
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
        return db.execute('SELECT COUNT(*) FROM jobs WHERE session_id=?',
                          (session_id,)).fetchone()[0] == 0


async def run(url: str, state: Path, pcm: bytes, expected_tool: str = 'family_calendar') -> dict:
    token = (state / 'adapter.token').read_text().strip()
    audit_path = state / 'events.jsonl'
    done = asyncio.Event()
    session_id = None
    audio_bytes = 0
    provider_error = None
    async with ClientSession() as http:
        async with http.ws_connect(url, headers={'Authorization': 'Bearer ' + token}) as ws:
            await ws.send_json({'type': 'start', 'sample_rate': 16000})
            while session_id is None:
                message = await asyncio.wait_for(ws.receive(), 40)
                if message.type != WSMsgType.TEXT:
                    raise RuntimeError('Echo session did not start')
                event = json.loads(message.data)
                if event.get('type') == 'error':
                    raise RuntimeError('Echo session failed to start')
                if event.get('type') == 'started':
                    session_id = event['session_id']

            async def receive():
                nonlocal audio_bytes, provider_error
                async for message in ws:
                    if message.type == WSMsgType.BINARY:
                        audio_bytes += len(message.data)
                    elif message.type == WSMsgType.TEXT:
                        event = json.loads(message.data)
                        if event.get('type') == 'error':
                            provider_error = 'Echo reported a provider error'

            async def send_audio():
                started = time.monotonic()
                for index in range(5000):
                    if done.is_set():
                        break
                    block = pcm[index * 640:(index + 1) * 640]
                    await ws.send_bytes(block or bytes(640))
                    await asyncio.sleep(max(0, started + (index + 1) * .02 - time.monotonic()))
                await ws.send_json({'type': 'stop'})

            receiver = asyncio.create_task(receive())
            sender = asyncio.create_task(send_audio())
            try:
                deadline = time.monotonic() + 90
                result = None
                while time.monotonic() < deadline:
                    if provider_error:
                        raise RuntimeError(provider_error)
                    if sender.done():
                        await sender
                        raise RuntimeError('Echo audio stream ended before the Family read completed')
                    if receiver.done():
                        await receiver
                        raise RuntimeError('Echo connection closed before the Family read completed')
                    try:
                        result = verify(read_audit(audit_path), session_id, expected_tool)
                    except (OSError, ValueError):
                        pass
                    if result and audio_bytes:
                        break
                    await asyncio.sleep(.5)
                if not result or not audio_bytes:
                    raise RuntimeError('Echo did not finish and speak the Family read')
                if not direct_read_has_no_job(state, session_id):
                    raise RuntimeError('Direct Family read entered the durable job queue')
                return {**result, 'audio_bytes': audio_bytes}
            finally:
                done.set()
                await asyncio.wait_for(sender, 12)
                await asyncio.wait_for(receiver, 12)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', default='family_today')
    parser.add_argument('--url', default='http://192.0.2.80:18867/echo')
    parser.add_argument('--state', type=Path, default=STATE)
    parser.add_argument('--runtime', type=Path, default=RUNTIME)
    parser.add_argument('--staging', action='store_true', help='Use the current staging Echo release')
    args = parser.parse_args()
    if args.staging:
        staging = Path.home() / 'Library/Application Support/Jarvis/Staging'
        current = json.loads((staging / 'current.json').read_text())
        args.runtime = staging / 'releases' / current['commit'] / 'source'
        args.state = staging / 'Echo'
        args.url = current['echo']
    cases = {case['name']: case for case in load_cases()}
    case = cases.get(args.case)
    if not case or case['expected_tool'] != 'family_calendar' or not case.get('voice_smoke'):
        parser.error('Choose a read-only Family calendar voice case')
    check_deployment(args.runtime)
    with tempfile.TemporaryDirectory(prefix='jarvis-echo-voice-smoke-') as directory:
        pcm = synthesize(case['utterance'], Path(directory))
        result = asyncio.run(run(args.url, args.state, pcm, case['expected_tool']))
    print(json.dumps({'ok': True, 'case': args.case, **result}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
