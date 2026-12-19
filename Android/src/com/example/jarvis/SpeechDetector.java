package com.example.jarvis;

/** Local PCM utterance boundaries. This is VAD, not speech recognition or a wake word. */
public final class SpeechDetector {
    public enum Event { NONE, START, END }
    private double noise = 120;
    private int voiced = 0, quiet = 0;
    private boolean speaking = false;
    public double rms = 0;
    public synchronized void reset() { noise=120;voiced=quiet=0;speaking=false;rms=0; }
    public synchronized Event process(byte[] data, int length) {
        if(length<2 || length%2!=0)return Event.NONE;
        double sum=0;
        for(int i=0;i<length;i+=2){int v=(short)((data[i]&255)|(data[i+1]<<8));sum+=(double)v*v;}
        rms=Math.sqrt(sum/(length/2));
        double threshold=Math.max(450,noise*3.2);
        boolean loud=rms>threshold;
        if(!speaking && !loud)noise=Math.min(900,noise*.985+rms*.015);
        if(loud){voiced++;quiet=0;}else{quiet++;voiced=0;}
        if(!speaking && voiced>=4){speaking=true;return Event.START;}
        if(speaking && quiet>=30){speaking=false;voiced=0;return Event.END;}
        return Event.NONE;
    }
}
