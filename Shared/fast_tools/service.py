"""Generate a launchd refresh definition; no installation/restart side effects."""
import argparse
from pathlib import Path
import plistlib
import sys

def definition(python, package_root, config):
    return {'Label':'com.ai.openclaw.henry-fast-tools',
            'ProgramArguments':[str(python),'-m','fast_tools.refresh','--config',str(config)],
            'EnvironmentVariables':{'PYTHONPATH':str(package_root)},
            'WorkingDirectory':str(package_root),'RunAtLoad':True,'KeepAlive':True,
            'ThrottleInterval':10,'Umask':0o077,'ProcessType':'Background'}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--config',type=Path,required=True)
    p.add_argument('--python',default=sys.executable);p.add_argument('--package-root',type=Path,default=Path(__file__).resolve().parent.parent)
    args=p.parse_args();sys.stdout.buffer.write(plistlib.dumps(definition(args.python,args.package_root,args.config)))
if __name__=='__main__':main()
