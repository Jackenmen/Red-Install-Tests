import java.util.ArrayList;

public class LLTest {
    @SuppressWarnings("unchecked")
    public static void main(String[] args) throws Throwable {
        var javaMajorVersion = Runtime.version().feature();
        var methodsToCall = new ArrayList<String[]>();
        methodsToCall.add(new String[]{"com.github.natanbc.lavadsp.natives.TimescaleNativeLibLoader", "loadTimescaleLibrary"});
        methodsToCall.add(new String[]{"moe.kyokobot.libdave.netty.NativeNettyDaveFactory", "ensureAvailable"});
        methodsToCall.add(new String[]{"com.sedmelluq.discord.lavaplayer.udpqueue.natives.UdpQueueManagerLibrary", "getInstance"});
        for (var methodDef : methodsToCall) {
            var cls = Class.forName(methodDef[0]);
            System.out.printf("\n%s.%s()\n---\n", cls.getSimpleName(), methodDef[1]);
            cls.getMethod(methodDef[1]).invoke(null);
        }
        System.out.print("\nFfmNettyDaveFactory.ensureAvailable()\n---\n");
        if (javaMajorVersion >= 22) {
            try {
                var cls = Class.forName("moe.kyokobot.libdave.netty.FfmNettyDaveFactory");
                cls.getMethod("ensureAvailable").invoke(null);
            }
            catch (ClassNotFoundException ex) {
                System.out.println("Class unavailable");
            }
        } else {
            System.out.println("Java version too low - skipped");
        }

        var classesToConstruct = new String[]{
            "com.sedmelluq.discord.lavaplayer.natives.aac.AacDecoder",
            "com.sedmelluq.discord.lavaplayer.natives.mp3.Mp3Decoder",
            "com.sedmelluq.discord.lavaplayer.natives.statistics.CpuStatistics",
            "com.sedmelluq.discord.lavaplayer.natives.vorbis.VorbisDecoder",
        };
        for (var classDef : classesToConstruct) {
            var cls = Class.forName(classDef);
            System.out.printf("\nnew %s()\n---\n", cls.getSimpleName());
            cls.getConstructor().newInstance();
        }

        {
            var cls = Class.forName("com.sedmelluq.discord.lavaplayer.natives.opus.OpusDecoder");
            System.out.printf("\nnew %s(48000, 2)\n---\n", cls.getSimpleName());
            cls.getConstructor(int.class, int.class).newInstance(48000, 2);
        }
        {
            var cls = Class.forName("com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder");
            System.out.printf("\nnew %s(48000, 2, 10)\n---\n", cls.getSimpleName());
            cls.getConstructor(int.class, int.class, int.class).newInstance(48000, 2, 10);
        }
        {
            var cls = Class.forName("com.sedmelluq.discord.lavaplayer.natives.samplerate.SampleRateConverter");
            System.out.printf("\nnew %s(ResamplingType.LINEAR, 2, 44100, 48000)\n---\n", cls.getSimpleName());
            var resamplingType = Class.forName("com.sedmelluq.discord.lavaplayer.natives.samplerate.SampleRateConverter$ResamplingType");
            var linear = resamplingType.getMethod("valueOf", String.class).invoke(null, "LINEAR");
            cls.getConstructor(resamplingType, int.class, int.class, int.class).newInstance(linear, 2, 44100, 48000);
        }
    }
}
