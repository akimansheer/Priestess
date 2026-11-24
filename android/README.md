# M3-01.1 麦克风验证

`mic-probe` 是独立的 Android 验证 App。它显示麦克风与通知授权状态、AudioRecord 实际返回的流格式、已读取帧数和非零帧数。非零帧数用于区分有信号的读数与全零数据。App 在内存中统计读数，采样内容无文件输出或网络上传。页面显示的采样率是应用读取的流格式。

## 构建与安装

使用 JDK 17、Android SDK Platform 35 和 Build Tools 34.0.0。通过 `ANDROID_HOME` 或 Android Studio 的本地 SDK 设置指向安装目录。在本目录运行以下 PowerShell 命令。

```powershell
.\gradlew.bat :mic-probe:assembleDebug :mic-probe:lintDebug
adb devices -l
adb -s <设备序列号> install -r mic-probe/build/outputs/apk/debug/mic-probe-debug.apk
```

## 真机记录

1. 打开「Priestess 麦克风验证」，记录顶部的机型、系统 API 和目标 API。
2. 点「开始监听」，按需允许麦克风和通知。授权窗口关闭后，再点「开始监听」。
3. 在前台说一句短语。间隔几秒记录两次帧数和实读格式。若 16 kHz 打开或读取失败，App 会尝试 48 kHz、44.1 kHz，并在状态中列出尝试结果。
4. 点「停止监听」，确认出现「麦克风已释放」，帧数保持稳定。再次开始并停止，确认重新采样成功。

可用 `adb -s <设备序列号> logcat -d -s PriestessMicProbe:I` 读取采样摘要。记录机型、实际格式、两次递增帧数、终态与重新启动结果。[M3 切片](../M3开发切片.md)
