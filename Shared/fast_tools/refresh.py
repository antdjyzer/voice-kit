"""Offline-testable refresh worker; source fetching never happens in tool.call.

Run with `python -m fast_tools.refresh --config /private/config.json`.
Source files are envelopes: {observed_at: epoch, source: string, data: {...}}.
The original observation time is retained even if a publisher/file is stuck.
"""
import argparse
import json
import os
from pathlib import Path
import threading
import time
from .core import DOMAINS, Store, timestamp, LONDON
from datetime import datetime
from .providers import CommandSource, HomeAssistant, subscribe_home, ChildSources

class FileSource:
    def __init__(self,path): self.path=Path(path)
    def signature(self):
        try:
            stat=self.path.stat();return (stat.st_ino,stat.st_mtime_ns,stat.st_size)
        except FileNotFoundError:return None
    def __call__(self):
        if self.path.stat().st_size>2_100_000: raise ValueError('Source too large')
        return json.loads(self.path.read_text())

class FamilyProjection(FileSource):
    """Adapter for the existing protected Family calendar publisher output."""
    def __call__(self):
        raw=super().__call__()
        if raw.get('calendar','Family')!='Family':raise ValueError('Wrong calendar')
        return {'observed_at':timestamp(raw['asof']), 'source':'iCloud Family',
                'data':{'calendar':'Family','events':raw['events'],
                        'from':datetime.fromtimestamp(timestamp(raw['asof']),LONDON).date().isoformat(),
                        'through':raw.get('through',datetime.fromtimestamp(timestamp(raw['asof']),LONDON).date().isoformat())}}

class Refresher:
    def __init__(self,store,sources,intervals=None,clock=time.monotonic):
        self.store=store;self.sources=sources;self.intervals=intervals or {};self.clock=clock
        self.due={};self.signatures={};self.locks={name:threading.Lock() for name in sources}
    def invalidate(self,domain):self.due[domain]=0
    def refresh(self,domain):
        if not self.locks[domain].acquire(blocking=False):return False
        try:
            envelope=self.sources[domain]()
            self.store.publish(domain,envelope['data'],envelope['observed_at'],envelope['source'])
            return True
        except Exception:
            self.store.fail(domain);return False
        finally:
            self.due[domain]=self.clock()+self.intervals.get(domain,max(1,DOMAINS[domain]/2))
            self.locks[domain].release()
    def tick(self):
        # Domain isolation: a slow school refresh never holds up home/calendar.
        workers=[]
        for name in self.sources:
            source=self.sources[name]
            if not self.locks[name].locked() and hasattr(source,'signature'):
                signature=source.signature()
                if signature!=self.signatures.get(name):self.invalidate(name)
                self.signatures[name]=signature
            if self.clock()>=self.due.get(name,0) and not self.locks[name].locked():
                worker=threading.Thread(target=self.refresh,args=(name,),daemon=True)
                worker.start();workers.append(worker)
        return workers

def main():
    p=argparse.ArgumentParser();p.add_argument('--config',required=True);p.add_argument('--once',action='store_true')
    args=p.parse_args();cfg=json.loads(Path(args.config).read_text())
    sources={};subscriptions=[]
    store=Store(cfg['cache'])
    for name,spec in cfg['sources'].items():
        if name not in DOMAINS:raise ValueError('Unknown domain')
        kind=spec.get('format','envelope')
        if kind=='children':
            sources[name]=ChildSources({child:CommandSource(child_spec['argv']) if child_spec.get('format')=='command' else FileSource(child_spec['path']) for child,child_spec in spec['sources'].items()})
        elif kind=='command':sources[name]=CommandSource(spec['argv'])
        elif kind=='homeassistant':
            provider=HomeAssistant(spec['url'],lambda key=spec['token_env']:os.environ[key],
                                   entities=spec.get('entities',[]),weather_entity=spec.get('weather_entity'))
            if name not in ('home','weather'):raise ValueError('Invalid HA domain')
            sources[name]=getattr(provider,name)
            if name=='home' and spec.get('subscribe',True):subscriptions.append(provider)
        elif kind=='family-projection':sources[name]=FamilyProjection(spec['path'])
        elif kind=='envelope':sources[name]=FileSource(spec['path'])
        else:raise ValueError('Unknown source format')
    refresh=Refresher(store,sources)
    if args.once:
        return 0 if all([refresh.refresh(name) for name in sources]) else 1
    for provider in subscriptions:
        import asyncio
        stop=threading.Event()
        thread=threading.Thread(target=lambda p=provider:asyncio.run(subscribe_home(store,p.url,p.token,p.entities,stop)),daemon=True)
        thread.start()
        # The subscription owns home; don't race a polling publisher against it.
        refresh.sources.pop('home',None)
    while True:
        refresh.tick();time.sleep(1)
if __name__=='__main__':raise SystemExit(main())
