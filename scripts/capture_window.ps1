# 화면 캡처 보조(Windows PowerShell): 카운트다운이 끝나는 순간 "맨 앞에 있는 창"만 PNG로 저장합니다.
# 전체 화면이 아니라 활성 창만 찍기 때문에 다른 창(메신저, 메일 등)의 내용이 담기지 않습니다.
# 제출 캡처를 직접 찍을 때 쓰세요. Win+Shift+S(캡처 도구)를 써도 같은 결과입니다.
#
# 사용 (WSL이 아니라 Windows 쪽 PowerShell 또는 WSL에서 powershell.exe로):
#   powershell.exe -ExecutionPolicy Bypass -File scripts\capture_window.ps1 -Out captures\1_index_show.png -Delay 8
#   1) 명령을 실행하면 카운트다운이 시작됩니다.
#   2) 그 사이에 캡처할 창(슬랙 스레드를 연 브라우저, 터미널 등)을 클릭해 맨 앞으로 가져옵니다.
#   3) 0이 되면 그 창이 저장됩니다.
# -FullScreen 을 주면 모든 모니터 전체를 찍습니다(다른 창이 보이지 않게 정리한 뒤에만 쓰세요).
param(
    [string]$Out = "capture.png",
    [int]$Delay = 8,
    [switch]$FullScreen,
    [int]$TopTrim = 8          # 창 위쪽의 투명 테두리에 비치는 뒤쪽 창의 얇은 줄을 잘라 낸다(픽셀)
)

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class WinCap {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    // 창 그림자·보이지 않는 테두리를 뺀 '보이는 경계'. GetWindowRect만 쓰면 뒤쪽 다른 창의 픽셀이 가장자리에 같이 찍힌다.
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr hWnd, int attr, out RECT rect, int size);
}
"@

# 화면 배율이 150% 등이어도 실제 픽셀 좌표로 찍으려면 DPI 인식을 System.Drawing/Forms를 불러오기 전에 켜야 한다.
# (늦으면 창보다 넓은 영역이 찍혀 작업 표시줄·뒤쪽 창이 같이 들어온다)
if (-not [WinCap]::SetProcessDpiAwarenessContext([IntPtr]-4)) { [WinCap]::SetProcessDPIAware() | Out-Null }
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
for ($i = $Delay; $i -gt 0; $i--) {
    Write-Host "$i 초 뒤에 캡처합니다. 캡처할 창을 클릭해 맨 앞으로 가져오세요..."
    Start-Sleep -Seconds 1
}

if ($FullScreen) {
    $b = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $x = $b.X; $y = $b.Y; $w = $b.Width; $h = $b.Height
} else {
    $r = New-Object WinCap+RECT
    $hwnd = [WinCap]::GetForegroundWindow()
    # DWMWA_EXTENDED_FRAME_BOUNDS = 9. 실패하면(구형 Windows 등) GetWindowRect로 대신한다.
    if ([WinCap]::DwmGetWindowAttribute($hwnd, 9, [ref]$r, [System.Runtime.InteropServices.Marshal]::SizeOf($r)) -ne 0) {
        [WinCap]::GetWindowRect($hwnd, [ref]$r) | Out-Null
    }
    $x = $r.Left; $y = $r.Top + $TopTrim; $w = $r.Right - $r.Left; $h = $r.Bottom - $r.Top - $TopTrim
}
if ($w -le 0 -or $h -le 0) { Write-Error "창 크기를 읽지 못했습니다."; exit 1 }

$bmp = New-Object System.Drawing.Bitmap $w, $h
$g = [System.Drawing.Graphics]::FromImage($bmp)
$g.CopyFromScreen($x, $y, 0, 0, $bmp.Size)
$g.Dispose()

$dir = Split-Path -Parent $Out
if ($dir -and -not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir | Out-Null }
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png)
$bmp.Dispose()
Write-Host "저장: $Out ($w x $h)"
