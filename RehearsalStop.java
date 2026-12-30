import java.lang.instrument.Instrumentation;
import java.nio.file.Files;
import java.nio.file.Path;
public class RehearsalStop {
    public static void premain(String marker, Instrumentation unused) {
        Thread t = new Thread(() -> {
            try {
                while (!Files.exists(Path.of(marker))) Thread.sleep(200);
                System.exit(0);
            } catch (InterruptedException e) { Thread.currentThread().interrupt(); }
        });
        t.setDaemon(true); t.start();
    }
}

