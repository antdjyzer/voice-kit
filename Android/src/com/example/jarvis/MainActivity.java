package com.example.jarvis;

import android.Manifest;
import android.app.Activity;
import android.os.*;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.media.*;
import android.media.audiofx.*;
import android.view.*;
import android.widget.*;
import org.json.*;
import java.io.*;
import java.security.*;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.concurrent.*;
import javax.net.ssl.*;
import okhttp3.*;
import okio.ByteString;

public class MainActivity extends Activity {
 private final Handler ui=new Handler(Looper.getMainLooper());
 private final SpeechDetector vad=new SpeechDetector();
 private final LinkedBlockingQueue<byte[]> playback=new LinkedBlockingQueue<>(160);
 private final Object trackLock=new Object();
 private final int BG=Color.rgb(13,20,30),PANEL=Color.rgb(23,34,48),INK=Color.rgb(235,241,248),MUTED=Color.rgb(157,177,198),ACCENT=Color.rgb(116,215,197);
 private TextView status,boundary,session,empty,lastBubble;private ProgressBar meter;
 private LinearLayout turns;private ScrollView scroll;private Button start,mute,end;
 private volatile WebSocket ws;private volatile boolean running=false,muted=false,speaking=false,output=false,aecEnabled=false;
 private volatile AudioRecord recorder;private AudioTrack track;private AcousticEchoCanceler aec;private NoiseSuppressor ns;
 private OkHttpClient client;private String token,url,lastRole="";private long lastTurn=0;private volatile int epoch=0,playbackEpoch=0;
 private AudioManager audio;private int oldMode;private boolean oldSpeaker,audioConfigured=false;
 private int dp(float n){return (int)(n*getResources().getDisplayMetrics().density+.5f);}
 private TextView text(String s,int size,int color){TextView t=new TextView(this);t.setText(s);t.setTextSize(size);t.setTextColor(color);return t;}
 private void gap(LinearLayout l,int h){Space s=new Space(this);l.addView(s,new LinearLayout.LayoutParams(1,dp(h)));}
 @Override public void onCreate(Bundle saved){super.onCreate(saved);audio=(AudioManager)getSystemService(AUDIO_SERVICE);buildUi();loadPairing();}
 private void buildUi(){
  LinearLayout root=new LinearLayout(this);root.setOrientation(1);root.setPadding(dp(30),dp(24),dp(30),dp(18));root.setBackgroundColor(BG);
  TextView name=text("JARVIS",32,INK);name.setTypeface(null,Typeface.BOLD);root.addView(name);
  root.addView(text("Jarvis · voice",14,MUTED));gap(root,12);
  status=text("Ready",19,ACCENT);root.addView(status);
  boundary=text("Microphone off · tap Start conversation",14,MUTED);root.addView(boundary);
  meter=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);meter.setMax(100);root.addView(meter,new LinearLayout.LayoutParams(-1,dp(6)));gap(root,10);
  scroll=new ScrollView(this);scroll.setFillViewport(true);turns=new LinearLayout(this);turns.setOrientation(1);scroll.addView(turns);root.addView(scroll,new LinearLayout.LayoutParams(-1,0,1));
  empty=text("Speak naturally. Your words and Jarvis’s replies will appear here.\n\nAudio is streamed only during a conversation. Leaving this screen stops the microphone.",20,MUTED);turns.addView(empty);gap(root,12);
  session=text("Local speech detection · encrypted tablet connection",12,MUTED);root.addView(session);gap(root,8);
  LinearLayout controls=new LinearLayout(this);controls.setGravity(Gravity.CENTER_VERTICAL);start=new Button(this);start.setText("Start conversation");mute=new Button(this);mute.setText("Mute mic");end=new Button(this);end.setText("End");
  controls.addView(start,new LinearLayout.LayoutParams(0,dp(56),2));controls.addView(mute,new LinearLayout.LayoutParams(0,dp(56),1));controls.addView(end,new LinearLayout.LayoutParams(0,dp(56),1));root.addView(controls);setContentView(root);
  mute.setEnabled(false);end.setEnabled(false);
  start.setOnClickListener(v->{if(checkSelfPermission(Manifest.permission.RECORD_AUDIO)!=PackageManager.PERMISSION_GRANTED)requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO},10);else connect();});
  mute.setOnClickListener(v->{muted=!muted;vad.reset();speaking=false;send("mute","muted",muted);mute.setText(muted?"Unmute mic":"Mute mic");boundary.setText(muted?"Microphone muted":"Listening · local speech detection");meter.setProgress(0);});
  end.setOnClickListener(v->stop("Conversation ended · microphone off",true));
 }
 private void loadPairing(){
  try{
   File f=new File(getFilesDir(),"pairing.json");String raw=new String(java.nio.file.Files.readAllBytes(f.toPath()),java.nio.charset.StandardCharsets.UTF_8);JSONObject p=new JSONObject(raw);url=p.getString("url");token=p.getString("token");
   if(!url.startsWith("wss://"))throw new IOException("Encrypted endpoint required");
   byte[] cert=android.util.Base64.decode(p.getString("certificate"),android.util.Base64.DEFAULT);
   X509Certificate ca=(X509Certificate)CertificateFactory.getInstance("X.509").generateCertificate(new ByteArrayInputStream(cert));
   KeyStore ks=KeyStore.getInstance(KeyStore.getDefaultType());ks.load(null,null);ks.setCertificateEntry("tablet",ca);
   TrustManagerFactory tm=TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm());tm.init(ks);X509TrustManager trust=(X509TrustManager)tm.getTrustManagers()[0];SSLContext ssl=SSLContext.getInstance("TLS");ssl.init(null,new TrustManager[]{trust},new SecureRandom());
   client=new OkHttpClient.Builder().sslSocketFactory(ssl.getSocketFactory(),trust).connectTimeout(10,TimeUnit.SECONDS).readTimeout(0,TimeUnit.SECONDS).pingInterval(20,TimeUnit.SECONDS).build();
  }catch(Exception e){status.setText("Not paired");boundary.setText("Connect USB so Jarvis can pair this tablet privately.");start.setEnabled(false);}
 }
 @Override public void onRequestPermissionsResult(int r,String[] permissions,int[] results){super.onRequestPermissionsResult(r,permissions,results);if(r==10 && results.length>0 && results[0]==PackageManager.PERMISSION_GRANTED)connect();else status.setText("Microphone permission is needed to talk");}
 private void connect(){
  if(ws!=null || running || client==null)return;final int generation=++epoch;start.setEnabled(false);end.setEnabled(true);status.setText("Connecting to Jarvis…");getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
  ws=client.newWebSocket(new Request.Builder().url(url).header("Authorization","Bearer "+token).build(),new WebSocketListener(){
   @Override public void onMessage(WebSocket socket,String message){if(generation!=epoch)return;try{event(new JSONObject(message),generation);}catch(Exception e){fail("Unrecognised response",generation);}}
   @Override public void onMessage(WebSocket socket,ByteString bytes){if(generation!=epoch || !running)return;if(!playback.offer(bytes.toByteArray()))fail("Audio connection too slow · please restart",generation);}
   @Override public void onFailure(WebSocket socket,Throwable t,Response response){if(generation!=epoch)return;String message=response!=null && response.code()==409?"Jarvis is busy on the Echo · try when it finishes":"Connection unavailable · microphone off";fail(message,generation);}
   @Override public void onClosed(WebSocket socket,int code,String reason){fail("Conversation closed · microphone off",generation);}
  });
 }
 private void event(JSONObject e,int generation)throws Exception{
  String type=e.optString("type");
  switch(type){
   case "hello":send("start","sample_rate",16000);break;
   case "started":ui.post(()->{if(generation==epoch)beginAudio(generation);});break;
   case "transcript":String role=e.optString("role"),delta=e.optString("delta");ui.post(()->{if(generation==epoch)addTranscript(role,delta);});break;
   case "speaker_start":output=true;ui.post(()->{if(generation==epoch)status.setText("Jarvis is speaking");});break;
   case "speaker_flush":flushPlayback();break;
   case "speaker_end":output=false;ui.post(()->{if(generation==epoch)status.setText(speaking?"You’re speaking":"Listening");});break;
   case "delegation":String state=e.optString("status");ui.post(()->{if(generation==epoch)session.setText("Henry backend · "+state+" · ending voice does not cancel admitted work");});break;
   case "error":fail(e.optString("message","Voice error"),generation);break;
   case "closed":fail("Conversation closed · microphone off",generation);break;
  }
 }
 private void send(String type,Object... fields){WebSocket socket=ws;if(socket==null)return;try{JSONObject o=new JSONObject();o.put("type",type);for(int i=0;i<fields.length;i+=2)o.put((String)fields[i],fields[i+1]);socket.send(o.toString());}catch(Exception ignored){}}
 private void beginAudio(int generation){
  if(running)return;
  try{
   oldMode=audio.getMode();oldSpeaker=audio.isSpeakerphoneOn();audioConfigured=true;audio.setMode(AudioManager.MODE_IN_COMMUNICATION);audio.setSpeakerphoneOn(true);
   int inputBuffer=Math.max(6400,AudioRecord.getMinBufferSize(16000,AudioFormat.CHANNEL_IN_MONO,AudioFormat.ENCODING_PCM_16BIT));
   recorder=new AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION,16000,AudioFormat.CHANNEL_IN_MONO,AudioFormat.ENCODING_PCM_16BIT,inputBuffer);
   if(recorder.getState()!=AudioRecord.STATE_INITIALIZED)throw new IOException("Microphone unavailable");
   if(AcousticEchoCanceler.isAvailable()){aec=AcousticEchoCanceler.create(recorder.getAudioSessionId());if(aec!=null){aec.setEnabled(true);aecEnabled=aec.getEnabled();}}
   if(NoiseSuppressor.isAvailable()){ns=NoiseSuppressor.create(recorder.getAudioSessionId());if(ns!=null)ns.setEnabled(true);}
   synchronized(trackLock){track=new AudioTrack.Builder().setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()).setAudioFormat(new AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_16BIT).setSampleRate(16000).setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build()).setBufferSizeInBytes(Math.max(16000,AudioTrack.getMinBufferSize(16000,AudioFormat.CHANNEL_OUT_MONO,AudioFormat.ENCODING_PCM_16BIT))).setTransferMode(AudioTrack.MODE_STREAM).build();track.play();}
   running=true;muted=false;vad.reset();recorder.startRecording();status.setText("Listening");boundary.setText("Microphone on · local utterance detection");session.setText(aecEnabled?"Native microphone · echo cancellation active":"Native microphone · echo cancellation unavailable");mute.setEnabled(true);end.setEnabled(true);
   Thread mic=new Thread(()->capture(generation),"jarvis-microphone");mic.start();new Thread(()->play(generation),"jarvis-speaker").start();
  }catch(Exception e){stop("Could not start audio · microphone off",true);}
 }
 private void capture(int generation){
  android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO);byte[] frame=new byte[640];int used=0,ticks=0;
  try{while(running && generation==epoch){AudioRecord r=recorder;if(r==null)break;int n=r.read(frame,used,frame.length-used,AudioRecord.READ_BLOCKING);if(n<=0)throw new IOException("Microphone stopped");used+=n;if(used<640)continue;used=0;
    if(muted)continue;SpeechDetector.Event transition=vad.process(frame,frame.length);
    if(transition==SpeechDetector.Event.START){speaking=true;ui.post(()->{if(generation==epoch){status.setText("You’re speaking");boundary.setText("Speech detected locally");}});}
    if(transition==SpeechDetector.Event.END){speaking=false;ui.post(()->{if(generation==epoch){boundary.setText("Utterance ended · listening for your next words");if(!output)status.setText("Listening");}});}
    WebSocket socket=ws;if(socket==null || socket.queueSize()>128000 || !socket.send(ByteString.of(frame.clone())))throw new IOException("Network too slow");
    if(++ticks%5==0){final int level=(int)Math.min(100,vad.rms/40);ui.post(()->{if(generation==epoch)meter.setProgress(level);});}
   }}catch(Exception e){fail("Audio connection interrupted · microphone off",generation);}
 }
 private void play(int generation){
  android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_AUDIO);
  try{while(running && generation==epoch){int version=playbackEpoch;byte[] b=playback.poll(200,TimeUnit.MILLISECONDS);if(b==null || version!=playbackEpoch)continue;for(int off=0;off<b.length && running && generation==epoch && version==playbackEpoch;){synchronized(trackLock){if(track==null)return;int n=track.write(b,off,Math.min(640,b.length-off),AudioTrack.WRITE_NON_BLOCKING);if(n<0)throw new IOException("Speaker failed");off+=n;}Thread.sleep(5);}}}catch(Exception e){fail("Speaker stopped · conversation ended",generation);}
 }
 private void flushPlayback(){playbackEpoch++;playback.clear();synchronized(trackLock){if(track!=null){try{track.pause();track.flush();if(running)track.play();}catch(Exception ignored){}}}output=false;}
 private void addTranscript(String role,String delta){
  if(delta.isEmpty())return;empty.setVisibility(View.GONE);long now=SystemClock.elapsedRealtime();
  if(lastBubble==null || !role.equals(lastRole) || now-lastTurn>2500){LinearLayout bubble=new LinearLayout(this);bubble.setOrientation(1);bubble.setPadding(dp(18),dp(12),dp(18),dp(12));bubble.setBackgroundColor(role.equals("You")?PANEL:BG);TextView label=text(role.equals("You")?"YOU":"HENRY",12,ACCENT);bubble.addView(label);lastBubble=text("",22,INK);lastBubble.setTextIsSelectable(true);bubble.addView(lastBubble);LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(-1,-2);p.bottomMargin=dp(10);turns.addView(bubble,p);while(turns.getChildCount()>81)turns.removeViewAt(1);lastRole=role;}
  lastBubble.append(delta);lastTurn=now;scroll.post(()->scroll.fullScroll(View.FOCUS_DOWN));
 }
 private void fail(String message,int generation){ui.post(()->{if(generation==epoch)stop(message,false);});}
 private void stop(String message,boolean graceful){
  ++epoch;running=false;muted=false;speaking=false;output=false;WebSocket socket=ws;ws=null;if(socket!=null){if(graceful)socket.send("{\"type\":\"stop\"}");socket.close(1000,"Tablet conversation ended");}
  AudioRecord r=recorder;recorder=null;if(r!=null){try{r.stop();}catch(Exception ignored){}r.release();}
  flushPlayback();synchronized(trackLock){if(track!=null){try{track.stop();}catch(Exception ignored){}track.release();track=null;}}
  if(aec!=null){aec.release();aec=null;}if(ns!=null){ns.release();ns=null;}aecEnabled=false;vad.reset();
  if(audio!=null && audioConfigured){audio.setMode(oldMode);audio.setSpeakerphoneOn(oldSpeaker);audioConfigured=false;}getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
  status.setText(message);boundary.setText("Microphone off");meter.setProgress(0);start.setEnabled(client!=null);mute.setEnabled(false);mute.setText("Mute mic");end.setEnabled(false);
 }
 @Override protected void onPause(){super.onPause();if(ws!=null || running)stop("Paused · microphone off",true);}
 @Override protected void onDestroy(){if(ws!=null || running)stop("Closed",true);if(client!=null){client.dispatcher().executorService().shutdown();client.connectionPool().evictAll();}super.onDestroy();}
}
