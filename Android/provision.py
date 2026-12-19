"""Provision only the tablet transport; never alter/restart Echo services."""
import base64
import json
import os
from pathlib import Path
import plistlib
import secrets
import shutil
import subprocess

SOURCE = Path(__file__).parent
ROOT = Path.home() / 'Library/Application Support/Jarvis'
STATE = ROOT / 'Tablet'
RUNTIME = ROOT / 'TabletRuntime'
LABEL = 'com.ai.openclaw.jarvis-tablet'

def setup(host='192.0.2.80'):
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    RUNTIME.mkdir(mode=0o700, parents=True, exist_ok=True)
    for directory in [STATE, RUNTIME]:
        directory.chmod(0o700)
    token = STATE / 'device.token'
    if not token.exists():
        token.write_text(secrets.token_urlsafe(32))
    token.chmod(0o600)
    cert, key = STATE / 'server.pem', STATE / 'server.key'
    if not cert.exists():
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-sha256','-nodes','-days','365','-subj','/CN=Jarvis Tablet','-addext',f'subjectAltName=IP:{host},IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    key.chmod(0o600)
    (STATE / 'config.json').write_text(json.dumps({'adapter_url':f'http://{host}:18867/echo','adapter_token_file':str(ROOT/'Echo/adapter.token')}))
    (STATE / 'config.json').chmod(0o600)
    shutil.copy2(SOURCE/'proxy.py',RUNTIME/'proxy.py')
    python = ROOT/'EchoRuntime/.venv/bin/python'
    plist = {'Label':LABEL,'ProgramArguments':[str(python),str(RUNTIME/'proxy.py'),'--state',str(STATE),'--host',host,'--port','18869'],'WorkingDirectory':str(RUNTIME),'RunAtLoad':True,'KeepAlive':True,'ThrottleInterval':10,'Umask':0o077,'StandardOutPath':str(STATE/'service.stdout.log'),'StandardErrorPath':str(STATE/'service.stderr.log')}
    dest=Path.home()/'Library/LaunchAgents'/(LABEL+'.plist')
    if dest.exists():
        raise SystemExit('Tablet service already provisioned; inspect before replacing it.')
    with dest.open('xb') as f:
        os.fchmod(f.fileno(),0o600)
        plistlib.dump(plist,f)
    subprocess.run(['launchctl','bootstrap',f'gui/{os.getuid()}',str(dest)],check=True)
    print('Installed tablet-only transport; Echo adapter and owner relay unchanged.')

def pair(host='192.0.2.80'):
    serial = os.environ['ANDROID_SERIAL'].strip()
    if not serial: raise ValueError('Set ANDROID_SERIAL')
    certificate=__import__('ssl').PEM_cert_to_DER_cert((STATE/'server.pem').read_text())
    pairing=json.dumps({'url':f'wss://{host}:18869/voice','token':(STATE/'device.token').read_text().strip(),'certificate':base64.b64encode(certificate).decode()}).encode()
    subprocess.run(['adb','-s',serial,'shell','run-as','com.example.jarvis','mkdir','-p','files'],check=True)
    subprocess.run(['adb','-s',serial,'shell',"run-as com.example.jarvis sh -c 'cat > files/pairing.json'"],input=pairing,check=True)
    subprocess.run(['adb','-s',serial,'shell','run-as','com.example.jarvis','chmod','600','files/pairing.json'],check=True)
    print('Paired tablet privately over USB. No provider/Gateway/Echo master credential copied.')

if __name__=='__main__':
    import sys
    {'setup':setup,'pair':pair}[sys.argv[1]]()
