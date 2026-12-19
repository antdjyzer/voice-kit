"""Small reproducible Java/Android build, no Gradle daemon or source credentials."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import urllib.request
import zipfile

ROOT=Path(__file__).parent.resolve()
SDK=Path(os.environ.get('ANDROID_HOME',str(Path.home()/'Library/Android/sdk')))
JAVA=Path(os.environ.get('JAVA_HOME','/opt/homebrew/opt/openjdk@17/libexec/openjdk.jdk/Contents/Home'))
TOOLS=SDK/'build-tools/35.0.0'
JAR=SDK/'platforms/android-35/android.jar'
DEPS=ROOT/'deps'
BUILD=ROOT/'build'
PRIVATE=Path.home()/'Library/Application Support/Jarvis/Tablet'
for directory in (BUILD/'classes',BUILD/'dex',BUILD/'tests'):
    if directory.exists(): shutil.rmtree(directory)
for p in [DEPS,BUILD,PRIVATE,BUILD/'classes',BUILD/'dex']:
    p.mkdir(parents=True,exist_ok=True)
PRIVATE.chmod(0o700)
artifacts=[('com/squareup/okhttp3/okhttp/4.12.0','okhttp-4.12.0.jar'),('com/squareup/okio/okio-jvm/3.6.0','okio-jvm-3.6.0.jar'),('org/jetbrains/kotlin/kotlin-stdlib/1.8.21','kotlin-stdlib-1.8.21.jar'),('org/jetbrains/kotlin/kotlin-stdlib-jdk8/1.8.21','kotlin-stdlib-jdk8-1.8.21.jar'),('org/jetbrains/kotlin/kotlin-stdlib-jdk7/1.8.21','kotlin-stdlib-jdk7-1.8.21.jar'),('org/jetbrains/annotations/13.0','annotations-13.0.jar')]
for path,name in artifacts:
    dest=DEPS/name
    if not dest.exists():
        urllib.request.urlretrieve('https://repo.maven.apache.org/maven2/'+path+'/'+name,dest)
    # Maven Central's published digest catches corrupt/incomplete downloads.
    expected=urllib.request.urlopen('https://repo.maven.apache.org/maven2/'+path+'/'+name+'.sha1',timeout=20).read().decode().strip()
    if hashlib.sha1(dest.read_bytes()).hexdigest()!=expected:
        raise SystemExit('Dependency checksum mismatch: '+name)
env={**os.environ,'JAVA_HOME':str(JAVA),'PATH':str(JAVA/'bin')+':'+os.environ['PATH']}
def run(args):subprocess.run([str(a) for a in args],check=True,env=env)
jars=sorted(DEPS.glob('*.jar'))
run([JAVA/'bin/javac','--release','8','-d',BUILD/'tests',ROOT/'src/com/example/jarvis/SpeechDetector.java',ROOT/'tests/SpeechDetectorTest.java'])
run([JAVA/'bin/java','-cp',BUILD/'tests','SpeechDetectorTest'])
run([JAVA/'bin/javac','-source','8','-target','8','-Xlint:-options','-cp',os.pathsep.join(map(str,[JAR,*jars])),'-d',BUILD/'classes',*sorted((ROOT/'src').rglob('*.java'))])
run([TOOLS/'aapt2','link','-o',BUILD/'base.apk','--manifest',ROOT/'AndroidManifest.xml','-I',JAR])
run([TOOLS/'d8','--min-api','26','--lib',JAR,'--output',BUILD/'dex',*sorted((BUILD/'classes').rglob('*.class')),*jars])
with zipfile.ZipFile(BUILD/'base.apk','a',compression=zipfile.ZIP_STORED) as apk:
    for dex in (BUILD/'dex').glob('*.dex'):
        apk.write(dex,dex.name)
    metadata_path = os.environ.get('JARVIS_BUILD_METADATA_JSON')
    if metadata_path:
        metadata = json.loads(Path(metadata_path).read_text())
        apk.writestr('assets/jarvis-build.json', json.dumps(metadata, sort_keys=True))
run([TOOLS/'zipalign','-f','4',BUILD/'base.apk',BUILD/'aligned.apk'])
password=PRIVATE/'signing-password'
if not password.exists():password.write_text(secrets.token_urlsafe(32));password.chmod(0o600)
env['JARVIS_SIGNING_PASSWORD']=password.read_text().strip()
key=PRIVATE/'signing.jks'
if not key.exists():
    run([JAVA/'bin/keytool','-genkeypair','-keystore',key,'-storepass:env','JARVIS_SIGNING_PASSWORD','-keypass:env','JARVIS_SIGNING_PASSWORD','-alias','jarvis','-keyalg','RSA','-keysize','2048','-validity','3650','-dname','CN=Private Jarvis Tablet'])
    key.chmod(0o600)
run([TOOLS/'apksigner','sign','--ks',key,'--ks-key-alias','jarvis','--ks-pass','env:JARVIS_SIGNING_PASSWORD','--out',BUILD/'jarvis.apk',BUILD/'aligned.apk'])
run([TOOLS/'apksigner','verify','--verbose',BUILD/'jarvis.apk'])
print('Built and verified',BUILD/'jarvis.apk')
