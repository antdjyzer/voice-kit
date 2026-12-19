"""Synthetic, temporary demo. Never connects to real accounts or devices."""
import json
import statistics
import tempfile
import time
from pathlib import Path
from datetime import datetime,timedelta
from .core import Store,Tools,Policy,LONDON,DOMAINS,context

def main():
    with tempfile.TemporaryDirectory(prefix='jarvis-tool-demo-') as tmp:
        now=time.time();today=datetime.fromtimestamp(now,LONDON).date();day=today.isoformat()
        store=Store(Path(tmp)/'cache.sqlite')
        fixtures={
            'agenda':{'calendar':'Family','events':[{'title':'SYNTHETIC: family walk','start':day,'end':(today+timedelta(days=1)).isoformat()}]},
            'school':{'children':{'example':{day:{'first_lesson':'SYNTHETIC: maths','kit':['PE kit']}}}},
            'homework':{'children':{'example':{day:{'assignments':[{'title':'SYNTHETIC: reading','completion':'unknown'}]}}}},
            'weather':{'days':{day:{'hourly':[{'time':'12:00','temperature_c':8,'precipitation_mm':.5}],'sunrise':'07:30','sunset':'16:00'}}},
            'home':{'entities':{'light.example':{'state':'off'}}},
        }
        for name,data in fixtures.items():store.publish(name,data,now,'SYNTHETIC FIXTURE')
        tools=Tools(store,Policy(frozenset(['clock',*DOMAINS,'requests','home.write']),frozenset(['example']),frozenset(['light.example'])),
                    status_reader=lambda *_:{'status':'fresh','data':{'requests':[]}},
                    home_writer=lambda *_:{'status':'queued','data':{'note':'SIMULATED; no device action'}})
        for name,args in [('clock.get',{}),('agenda.get',{}),('school.get_day',{'child':'example'}),('homework.get_status',{'child':'example'}),('weather.get',{}),('home.get_state',{'entity':'light.example'}),('home.set_state',{'entity':'light.example','state':'on','request_id':'demo'}),('requests.get_status',{})]:
            print(json.dumps({'tool':name,**tools.call(name,args,client='demo')}))
        timings=[]
        for _ in range(1000):
            start=time.perf_counter();tools.call('agenda.get');timings.append((time.perf_counter()-start)*1000)
        print(json.dumps({'benchmark':'1000 synthetic cached agenda reads','p50_ms':statistics.median(timings),'p95_ms':sorted(timings)[949]}))
if __name__=='__main__':main()
