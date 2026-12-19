import asyncio,json
from pathlib import Path
from aiohttp import ClientSession,WSMsgType
async def main():
 token=(Path.home()/'Library/Application Support/Jarvis/Echo/adapter.token').read_text().strip()
 async with ClientSession() as http:
  async with http.ws_connect('http://127.0.0.1:18867/echo',headers={'Authorization':'Bearer '+token}) as ws:
   await ws.send_json({'type':'start','sample_rate':16000})
   async for msg in ws:
    if msg.type!=WSMsgType.TEXT:continue
    e=json.loads(msg.data)
    if e['type']=='started':break
   async def silence():
    for _ in range(125):await ws.send_bytes(bytes(640));await asyncio.sleep(.02)
   task=asyncio.create_task(silence())
   await ws.send_json({'type':'mute','muted':True});await asyncio.sleep(.3)
   await ws.send_json({'type':'mute','muted':False});await asyncio.sleep(.3)
   await ws.send_json({'type':'interrupt'});await task;await ws.send_json({'type':'stop'})
   async for msg in ws:
    if msg.type==WSMsgType.TEXT:print(msg.data)
asyncio.run(main())
