#!/usr/bin/env python3
"""Inject one WAV after session.started, then continuous silence; capture returned PCM."""
import argparse,asyncio,json,time,wave
from pathlib import Path
from aiohttp import ClientSession,WSMsgType
async def main(args):
    token=args.token_file.read_text().strip();events=[];audio=bytearray();spoken=[]
    with wave.open(str(args.input),'rb') as f:
        assert f.getnchannels()==1 and f.getsampwidth()==2 and f.getframerate()==16000
        pcm=f.readframes(f.getnframes())
    async with ClientSession() as http:
        async with http.ws_connect(args.url,headers={'Authorization':'Bearer '+token}) as ws:
            await ws.send_json({'type':'start','sample_rate':16000})
            async def sender():
                await asyncio.sleep(.4)
                start=time.monotonic()
                for i in range(int(args.seconds/.02)):
                    block=pcm[i*640:(i+1)*640]
                    await ws.send_bytes(block or bytes(640))
                    await asyncio.sleep(max(0,start+(i+1)*.02-time.monotonic()))
                await ws.send_json({'type':'stop'})
            task=None
            async for msg in ws:
                if msg.type==WSMsgType.TEXT:
                    e=json.loads(msg.data);events.append(e)
                    if e['type']=='started':task=asyncio.create_task(sender())
                    if e['type'] in ('transcript','error','delegation'):print(json.dumps(e),flush=True)
                elif msg.type==WSMsgType.BINARY:audio.extend(msg.data)
            if task:await task
    args.output.parent.mkdir(parents=True,exist_ok=True)
    with wave.open(str(args.output),'wb') as f:f.setnchannels(1);f.setsampwidth(2);f.setframerate(16000);f.writeframes(audio)
    args.output.with_suffix('.json').write_text(json.dumps({'events':events,'output_bytes':len(audio)},indent=2))
    print(json.dumps({'output_bytes':len(audio),'seconds':len(audio)/32000,'output':str(args.output)}))
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--url',default='http://127.0.0.1:18867/echo');p.add_argument('--token-file',type=Path,default=Path.home()/'Library/Application Support/Jarvis/Echo/adapter.token');p.add_argument('--input',type=Path,required=True);p.add_argument('--output',type=Path,default=Path('logs/smoke.wav'));p.add_argument('--seconds',type=float,default=20)
    asyncio.run(main(p.parse_args()))
