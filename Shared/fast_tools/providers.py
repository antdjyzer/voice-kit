"""Bounded source adapters. These run ONLY in refresh workers, never reads."""
import json
import os
import subprocess
import time
from urllib.request import Request, urlopen
from .core import LONDON, timestamp
from datetime import datetime

class CommandSource:
    """Explicit local publisher returning a version-one envelope; no shell."""
    def __init__(self,argv,timeout=20):
        if not isinstance(argv,list) or not argv or not all(isinstance(x,str) for x in argv):raise ValueError('argv required')
        self.argv=argv;self.timeout=timeout
    def __call__(self):
        # subprocess.run kills and reaps this direct child on timeout. Publishers
        # must not daemonize or start detached descendants.
        result=subprocess.run(self.argv,capture_output=True,timeout=self.timeout,check=True)
        if len(result.stdout)>2_100_000:raise ValueError('Source too large')
        return json.loads(result.stdout)

class HomeAssistant:
    def __init__(self,url,token,entities=(),weather_entity=None,request=None,clock=time.time):
        self.url=url.rstrip('/');self.token=token;self.entities=frozenset(entities)
        self.weather_entity=weather_entity;self.clock=clock;self.request=request or self._request
    def _request(self,path,payload=None):
        request=Request(self.url+path,headers={'Authorization':'Bearer '+self.token(),'Content-Type':'application/json'},
                        data=json.dumps(payload).encode() if payload is not None else None)
        with urlopen(request,timeout=8) as response:
            raw=response.read(2_100_001)
            if len(raw)>2_100_000:raise ValueError('Source too large')
            return json.loads(raw)
    def home(self):
        states=self.request('/api/states')
        return {'observed_at':self.clock(),'source':'Home Assistant', 'data':{'entities':{
            s['entity_id']:{'state':s['state'],'brightness':s.get('attributes',{}).get('brightness'),
                            'observed_at':self.clock()}
            for s in states if s['entity_id'] in self.entities}}}
    def weather(self):
        if not self.weather_entity:raise ValueError('weather entity required')
        response=self.request('/api/services/weather/get_forecasts?return_response',
                              {'entity_id':self.weather_entity,'type':'hourly'})
        forecast=response['service_response'][self.weather_entity]['forecast']
        days={}
        for entry in forecast:
            when=datetime.fromtimestamp(timestamp(entry['datetime']),LONDON)
            day=days.setdefault(when.date().isoformat(),{'hourly':[]})
            # HA precipitation is an amount; probability is present only when supplied.
            item={'time':when.isoformat(),'temperature_c':entry.get('temperature'),'condition':entry.get('condition')}
            for source,target in [('precipitation','precipitation_mm'),('precipitation_probability','rain_probability_pct'),('wind_speed','wind_speed')]:
                if source in entry:item[target]=entry[source]
            day['hourly'].append(item)
        state=self.request('/api/states/'+self.weather_entity)
        attributes=state.get('attributes',{})
        if attributes.get('temperature_unit')!='°C' or attributes.get('precipitation_unit','mm')!='mm':
            raise ValueError('Expected Celsius and millimetres')
        for day in days.values():
            temperatures=[x['temperature_c'] for x in day['hourly'] if isinstance(x['temperature_c'],(int,float))]
            day.update(low_c=min(temperatures) if temperatures else None,high_c=max(temperatures) if temperatures else None,
                       wind_speed_unit=attributes.get('wind_speed_unit'))
        # next_* attributes cover only their own local dates; never label tomorrow's sunrise as today's.
        sun=self.request('/api/states/sun.sun').get('attributes',{})
        for attr,key in [('next_rising','sunrise'),('next_setting','sunset')]:
            if sun.get(attr):
                when=datetime.fromtimestamp(timestamp(sun[attr]),LONDON)
                if when.date().isoformat() in days:days[when.date().isoformat()][key]=when.isoformat()
        return {'observed_at':self.clock(),'source':'Home Assistant '+self.weather_entity,'data':{'days':days}}

class HomeEvents:
    """State-change subscription reducer, with reconnect snapshot reconciliation.

    Feed from an authenticated HA websocket in a publisher. Subscribe first, then
    get_states. Buffer events while snapshot is in flight and apply them after it.
    Socket loss invalidates the published cache until a new snapshot arrives.
    """
    def __init__(self,store,entities):self.store=store;self.entities=frozenset(entities);self.reset()
    def reset(self):self.ready=False;self.pending=[];self.states={}
    def disconnect(self):
        self.reset()
        # Don't retain live-looking device state after a known disconnect.
        with self.store.connect() as db:db.execute("DELETE FROM snapshots WHERE domain='home'")
    def event(self,state):
        if not state or state.get('entity_id') not in self.entities:return
        if not self.ready:
            if len(self.pending)>=10000:raise ValueError('Reconciliation buffer exceeded')
            self.pending.append(state);return
        self.states[state['entity_id']]={'state':state['state'],'brightness':state.get('attributes',{}).get('brightness')}
        self.publish()
    def snapshot(self,states):
        self.states={s['entity_id']:{'state':s['state'],'brightness':s.get('attributes',{}).get('brightness')} for s in states if s['entity_id'] in self.entities}
        self.ready=True
        for state in self.pending:self.event(state)
        self.pending=[];self.publish()
    def publish(self):self.store.publish('home',{'entities':self.states},self.store.clock(),'Home Assistant subscription')

async def subscribe_home(store, url, token, entities, stop):
    """Reconnect with full reconciliation; periodic snapshot renews liveness."""
    import asyncio
    import aiohttp
    reducer=HomeEvents(store,entities)
    ws_url=url.rstrip('/').replace('https://','wss://').replace('http://','ws://')+'/api/websocket'
    while not stop.is_set():
        try:
            async with aiohttp.ClientSession() as session:
                async with session.ws_connect(ws_url,heartbeat=10) as ws:
                    await ws.receive_json(timeout=10)
                    await ws.send_json({'type':'auth','access_token':token()})
                    if (await ws.receive_json(timeout=10)).get('type')!='auth_ok':raise ValueError('HA authentication failed')
                    await ws.send_json({'id':1,'type':'subscribe_events','event_type':'state_changed'})
                    ident=2
                    await ws.send_json({'id':ident,'type':'get_states'})
                    due=time.monotonic()+10
                    while not stop.is_set():
                        try:message=await ws.receive_json(timeout=1)
                        except asyncio.TimeoutError:message={}
                        if message.get('type')=='event':reducer.event(message['event']['data'].get('new_state'))
                        elif message.get('id')==ident and message.get('type')=='result':
                            if not message.get('success'):raise ValueError('Snapshot failed')
                            reducer.snapshot(message['result'])
                        elif message.get('type')=='result' and message.get('success') is False:raise ValueError('Subscription failed')
                        if time.monotonic()>=due:
                            if not reducer.ready:raise ValueError('Snapshot timeout')
                            reducer.ready=False;ident+=1
                            await ws.send_json({'id':ident,'type':'get_states'});due=time.monotonic()+10
        except Exception:
            reducer.disconnect()
            await asyncio.sleep(2)

class ChildSources:
    """Merge independent child publishers without laundering observation age.

    Each source returns a normal children envelope containing only its expected
    child. Failures retain that child's original observation, never renew it.
    """
    def __init__(self,sources):self.sources=sources;self.last={}
    def signature(self):
        return tuple((child,source.signature()) for child,source in self.sources.items() if hasattr(source,'signature'))
    def __call__(self):
        from concurrent.futures import ThreadPoolExecutor
        def collect(child,source):
            try:
                envelope=source()
                if set(envelope['data']['children'])!={child}:raise ValueError('Child scope mismatch')
                if not isinstance(envelope['observed_at'],(float,int)):raise ValueError('Missing observation')
                return child,envelope
            except Exception:return child,None
        with ThreadPoolExecutor(max_workers=max(1,len(self.sources))) as pool:
            results=list(pool.map(lambda item:collect(*item),self.sources.items()))
        for child,envelope in results:
            if envelope is not None and envelope['observed_at']>=self.last.get(child,{}).get('observed_at',float('-inf')):self.last[child]=envelope
        if not self.last:raise ValueError('No verified child sources')
        children={}
        for child,envelope in self.last.items():
            children[child]={day:{**record,'_observed_at':envelope['observed_at'],'_source':envelope['source']}
                             for day,record in envelope['data']['children'][child].items()}
        return {'observed_at':max(x['observed_at'] for x in self.last.values()),
                'source':'scoped child publishers','data':{'children':children}}
