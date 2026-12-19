"""Independent tool CLI: PYTHONPATH=Shared python -m fast_tools --help."""
import argparse
import json
import math
import time
from .core import NAMES, context
from .runtime import build

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',required=True);p.add_argument('--tool',choices=NAMES)
    p.add_argument('--args',default='{}');p.add_argument('--client',default='local-test')
    p.add_argument('--context',action='store_true');p.add_argument('--benchmark',type=int,default=0)
    args=p.parse_args();tools=build(config_path=args.config)
    if args.context:print(context(tools,args.client));return
    if not args.tool:p.error('--tool or --context is required')
    if args.benchmark and (args.tool=='home.set_state' or not 1<=args.benchmark<=10000):p.error('Benchmark requires 1–10000 read-only calls')
    values=json.loads(args.args)
    if args.benchmark:
        timings=[];result=None
        for _ in range(args.benchmark):
            start=time.perf_counter();result=tools.call(args.tool,values,client=args.client);timings.append((time.perf_counter()-start)*1000)
        timings.sort()
        print(json.dumps({'count':len(timings),'p50_ms':timings[len(timings)//2],'p95_ms':timings[math.ceil(len(timings)*.95)-1],'last_status':result['status']}))
    else:print(json.dumps(tools.call(args.tool,values,client=args.client),indent=2))
if __name__=='__main__':main()
