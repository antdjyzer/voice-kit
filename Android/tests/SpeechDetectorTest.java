import com.example.jarvis.SpeechDetector;
public class SpeechDetectorTest {
 public static void main(String[] args){
  SpeechDetector v=new SpeechDetector();byte[] silence=new byte[640],speech=new byte[640],noise=new byte[640];
  for(int i=0;i<640;i+=2){short s=(short)(Math.sin(i*.13)*3500);speech[i]=(byte)s;speech[i+1]=(byte)(s>>8);noise[i]=50;}
  for(int n=0;n<100;n++)check(v.process(noise,640)==SpeechDetector.Event.NONE,"noise false positive");
  check(v.process(speech,640)==SpeechDetector.Event.NONE,"single spike is not speech");v.process(silence,640);
  for(int n=0;n<3;n++)check(v.process(speech,640)==SpeechDetector.Event.NONE,"onset too early");
  check(v.process(speech,640)==SpeechDetector.Event.START,"onset missing");
  for(int n=0;n<29;n++)check(v.process(silence,640)==SpeechDetector.Event.NONE,"offset too early");
  check(v.process(silence,640)==SpeechDetector.Event.END,"offset missing");
  check(v.process(silence,639)==SpeechDetector.Event.NONE,"odd PCM accepted");
  v.reset();check(v.rms==0,"reset failed");System.out.println("VAD boundary/noise/spike/reset checks passed");
 }
 static void check(boolean ok,String message){if(!ok)throw new AssertionError(message);}
}
