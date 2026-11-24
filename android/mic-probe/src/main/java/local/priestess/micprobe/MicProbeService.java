package local.priestess.micprobe;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;

public final class MicProbeService extends Service {
    static final String STOP = "local.priestess.micprobe.STOP";
    private static final String TAG = "PriestessMicProbe";
    private static final String CHANNEL = "mic_probe";
    static volatile boolean running;
    static volatile String status = "监听已停止";
    private Thread reader;
    private volatile boolean stopping;

    @Override public IBinder onBind(Intent intent) {
        return null;
    }

    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent == null || STOP.equals(intent.getAction())) {
            if (reader == null) stopSelf();
            else {
                stopping = true;
                status = "正在停止…";
            }
            return START_NOT_STICKY;
        }
        if (reader != null) return START_NOT_STICKY;
        try {
            startForeground(1, notification());
        } catch (IllegalStateException | SecurityException error) {
            status = "无法启动麦克风服务（" + error.getClass().getSimpleName() + "）";
            Log.w(TAG, status);
            stopSelf();
            return START_NOT_STICKY;
        }
        running = true;
        status = "准备采样…";
        reader = new Thread(this::capture, "mic-probe");
        reader.start();
        return START_NOT_STICKY;
    }

    private Notification notification() {
        getSystemService(NotificationManager.class).createNotificationChannel(
                new NotificationChannel(CHANNEL, "麦克风验证", NotificationManager.IMPORTANCE_LOW));
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, ProbeActivity.class),
                PendingIntent.FLAG_IMMUTABLE);
        PendingIntent stop = PendingIntent.getService(this, 1,
                new Intent(this, MicProbeService.class).setAction(STOP), PendingIntent.FLAG_IMMUTABLE);
        return new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.ic_btn_speak_now)
                .setContentTitle("正在验证麦克风")
                .setContentText("点击返回采样状态")
                .setContentIntent(open)
                .setOngoing(true)
                .addAction(new Notification.Action.Builder(null, "停止监听", stop).build())
                .build();
    }

    private void capture() {
        StringBuilder attempts = new StringBuilder();
        String result = "";
        for (int rate : new int[]{16_000, 48_000, 44_100}) {
            if (stopping) break;
            try {
                result = read(rate, attempts);
                break;
            } catch (IllegalArgumentException | IllegalStateException error) {
                attempts.append(rate).append(" Hz ").append(error.getMessage()).append('\n');
                Log.i(TAG, "rate=" + rate + " failure=" + error.getMessage());
            } catch (SecurityException error) {
                attempts.append("麦克风权限不可用\n");
                break;
            }
        }
        String summary = "监听已停止，麦克风已释放\n" + result + attempts;
        new Handler(Looper.getMainLooper()).post(() -> {
            status = summary;
            running = false;
            Log.i(TAG, summary);
            stopForeground(STOP_FOREGROUND_REMOVE);
            stopSelf();
        });
    }

    private String read(int rate, StringBuilder attempts) {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            throw new SecurityException("麦克风权限不可用");
        }
        int bytes = AudioRecord.getMinBufferSize(rate, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT);
        if (bytes <= 0) throw new IllegalArgumentException("缓冲区查询失败 " + bytes);
        AudioRecord recorder = new AudioRecord(MediaRecorder.AudioSource.MIC, rate,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                Math.max(bytes, rate / 5));
        try {
            if (recorder.getState() != AudioRecord.STATE_INITIALIZED) {
                throw new IllegalStateException("录音初始化失败");
            }
            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                throw new IllegalStateException("录音未开始");
            }
            AudioFormat format = recorder.getFormat();
            String details = "请求 " + rate + " Hz · 实读格式 " + format.getSampleRate()
                    + " Hz / " + format.getChannelCount() + " 声道 / PCM 16 位\n";
            short[] buffer = new short[1024];
            long frames = 0;
            long signalFrames = 0;
            long lastUpdate = SystemClock.elapsedRealtime();
            long lastData = lastUpdate;
            while (!stopping) {
                int count = recorder.read(buffer, 0, buffer.length, AudioRecord.READ_NON_BLOCKING);
                long now = SystemClock.elapsedRealtime();
                if (count < 0 || (count == 0 && now - lastData >= 2_000)) {
                    throw new IllegalStateException("读取失败或超时 " + count);
                }
                if (count == 0) {
                    SystemClock.sleep(20);
                    continue;
                }
                lastData = now;
                frames += count;
                for (int i = 0; i < count; i++) if (buffer[i] != 0) signalFrames++;
                if (now - lastUpdate >= 1_000) {
                    status = details + counts(frames, signalFrames) + "\n" + attempts;
                    lastUpdate = now;
                }
            }
            return details + counts(frames, signalFrames) + "\n";
        } finally {
            recorder.release();
        }
    }

    private static String counts(long frames, long signalFrames) {
        return "已读取帧数 " + frames + " · 非零帧数 " + signalFrames;
    }

    @Override public void onDestroy() {
        stopping = true;
        super.onDestroy();
    }
}
