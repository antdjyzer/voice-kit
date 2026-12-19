"""Opt-in silent synthetic PCM test through the tablet TLS route and real adapter."""
import argparse
import asyncio
import json
from pathlib import Path
import ssl
import time
import wave
from aiohttp import ClientSession, WSMsgType

async def run(wav,output):
    state=Path.home()/'Library/Application Support/Jarvis/Tablet'
    with wave.open(str(wav),'rb') as f:
        assert (f.getframerate(),f.getnchannels(),f.getsampwidth())==(16000,1,2)
        pcm=f.readframes(f.getnframes())
    events=[];transcript={};count=0;started=asyncio.Event()
    tls=ssl.create_default_context(cafile=str(state/'server.pem'))
    async with ClientSession() as http:
        async with http.ws_connect('wss://192.0.2.80:18869/voice',ssl=tls,headers={'Authorization':'Bearer '+(state/'device.token').read_text().strip()}) as ws:
            async def feed():
                await started.wait()
                begin=time.monotonic()
                for i in range(750):
                    chunk=pcm[i*640:(i+1)*640].ljust(640,b'\0')
                    await ws.send_bytes(chunk)
                    await asyncio.sleep(max(0,begin+(i+1)*.02-time.monotonic()))
                await ws.send_json({'type':'stop'})
            sender=asyncio.create_task(feed())
            try:
                async with asyncio.timeout(50):
                    async for msg in ws:
                        if msg.type==WSMsgType.BINARY:
                            count+=len(msg.data)
                        elif msg.type==WSMsgType.TEXT:
                            e=json.loads(msg.data);events.append(e)
                            if e.get('type')=='hello':await ws.send_json({'type':'start','sample_rate':16000})
                            if e.get('type')=='started':started.set()
                            if e.get('type')=='transcript':
                                role=e.get('role');transcript[role]=transcript.get(role,'')+e.get('delta','')
                            if e.get('type')=='error':raise RuntimeError(e.get('message'))
            finally:
                sender.cancel()
                await asyncio.gather(sender,return_exceptions=True)
    result={'transcript':transcript,'output_pcm_bytes':count,'events':events,'passed':bool(transcript.get('You')) and bool(transcript.get('Henry')) and count>3200}
    output.write_text(json.dumps(result,indent=2));output.chmod(0o600)
    print(json.dumps({k:v for k,v in result.items() if k!='events'}))
    if not result['passed']:raise SystemExit(1)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--wav',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();asyncio.run(run(a.wav,a.output))
