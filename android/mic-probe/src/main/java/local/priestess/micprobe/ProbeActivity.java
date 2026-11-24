package local.priestess.micprobe;

import android.Manifest;
import android.app.Activity;
import android.app.NotificationManager;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

public final class ProbeActivity extends Activity {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private TextView status;
    private TextView permissions;
    private Button start;
    private Button stop;
    private String launchError;
    private final Runnable refresh = new Runnable() {
        @Override public void run() {
            boolean recordingGranted = checkSelfPermission(Manifest.permission.RECORD_AUDIO)
                    == PackageManager.PERMISSION_GRANTED;
            boolean notifications = getSystemService(NotificationManager.class).areNotificationsEnabled();
            show(permissions, "麦克风 " + (recordingGranted ? "已授权" : "未授权")
                    + "  ·  通知 " + (notifications ? "已开启" : "未开启"));
            show(status, launchError == null ? MicProbeService.status : launchError);
            start.setEnabled(!MicProbeService.running);
            stop.setEnabled(MicProbeService.running);
            handler.postDelayed(this, 250);
        }
    };

    private static void show(TextView view, String value) {
        if (!value.contentEquals(view.getText())) view.setText(value);
    }

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        int padding = (int) (24 * getResources().getDisplayMetrics().density);
        page.setPadding(padding, padding, padding, padding);
        page.setFitsSystemWindows(true);
        TextView title = new TextView(this);
        title.setTextSize(24);
        title.setText("麦克风采样验证");
        page.addView(title);
        TextView device = new TextView(this);
        device.setText(Build.MANUFACTURER + " " + Build.MODEL + " · Android API "
                + Build.VERSION.SDK_INT + " · 目标 API " + getApplicationInfo().targetSdkVersion);
        page.addView(device);
        permissions = new TextView(this);
        page.addView(permissions);
        start = new Button(this);
        start.setText("开始监听");
        start.setOnClickListener(view -> startProbe());
        page.addView(start);
        stop = new Button(this);
        stop.setText("停止监听");
        stop.setOnClickListener(view -> startService(new Intent(this, MicProbeService.class)
                .setAction(MicProbeService.STOP)));
        page.addView(stop);
        status = new TextView(this);
        status.setTextIsSelectable(true);
        page.addView(status);
        setContentView(page);
    }

    private void startProbe() {
        launchError = null;
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 1);
            return;
        }
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
                && !getPreferences(MODE_PRIVATE).getBoolean("notificationRequested", false)) {
            getPreferences(MODE_PRIVATE).edit().putBoolean("notificationRequested", true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 2);
            return;
        }
        try {
            startForegroundService(new Intent(this, MicProbeService.class));
        } catch (IllegalStateException | SecurityException error) {
            launchError = "无法开启监听（" + error.getClass().getSimpleName() + "）";
        }
    }

    @Override protected void onStart() {
        super.onStart();
        handler.post(refresh);
    }

    @Override protected void onStop() {
        handler.removeCallbacks(refresh);
        super.onStop();
    }
}
