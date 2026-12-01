// Runs inside Android via app_process (shell user), like scrcpy-server:
//   CLASSPATH=/data/local/tmp/icondump.jar app_process / IconDump <out dir> <package>...
// Android itself draws each app icon (adaptive and vector icons too) into <out>/<pkg>.png
// and prints "OK<TAB>package<TAB>label" per package.
import android.content.Context;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.Drawable;
import java.io.FileOutputStream;

public class IconDump {
    public static void main(String[] args) throws Exception {
        android.os.Looper.prepareMainLooper();
        Class<?> at = Class.forName("android.app.ActivityThread");
        Object thread = at.getMethod("systemMain").invoke(null);
        Context ctx = (Context) at.getMethod("getSystemContext").invoke(thread);
        PackageManager pm = ctx.getPackageManager();
        int size = 256;
        for (int i = 1; i < args.length; i++) {
            String pkg = args[i];
            try {
                ApplicationInfo ai = pm.getApplicationInfo(pkg, 0);
                Drawable d = pm.getApplicationIcon(ai);
                String label = pm.getApplicationLabel(ai).toString().replace('\t', ' ').replace('\n', ' ');
                Bitmap b = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888);
                Canvas c = new Canvas(b);
                d.setBounds(0, 0, size, size);
                d.draw(c);
                FileOutputStream f = new FileOutputStream(args[0] + "/" + pkg + ".png");
                b.compress(Bitmap.CompressFormat.PNG, 100, f);
                f.close();
                System.out.println("OK\t" + pkg + "\t" + label);
            } catch (Throwable t) {
                System.out.println("ERR\t" + pkg + "\t" + t);
            }
        }
        System.exit(0);
    }
}
