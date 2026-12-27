# MC 公屏监听脚本（由 AI 生成）
# 用法：把本脚本放到 Minecraft 版本的根目录（与 logs\latest.log 同一层），
#       双击 双击启动.bat 启动；它会持续跟踪日志并把 [CHAT] 行 POST 给 AstrBot。
# 发送地址：见脚本里的 $Url，按你的实际情况改 IP / 端口。
# 说明：本文件是带 BOM 的 UTF-8，Windows PowerShell 5.1 会按 UTF-8 读，中文不会乱码。

$ErrorActionPreference = "SilentlyContinue"
try {
  [Console]::OutputEncoding = [Text.Encoding]::UTF8
  $OutputEncoding = [Text.Encoding]::UTF8
} catch {}

$Url = "http://192.168.x.x:8766/mc/chat"   # <-- 必须填 AstrBot 那台机器的 IP；127.0.0.1 只指本机，发不到

$Log = Join-Path $PSScriptRoot "logs\latest.log"
if (-not (Test-Path -LiteralPath $Log)) {
  $up = Split-Path $PSScriptRoot -Parent
  $cand = Join-Path $up "logs\latest.log"
  if (Test-Path -LiteralPath $cand) { $Log = $cand }
}

Write-Host "MC 公屏桥已启动，发送到 $Url"
Write-Host "日志：$Log"

while ($true) {
  if (-not (Test-Path -LiteralPath $Log)) { Start-Sleep 5; continue }
  Get-Content -LiteralPath $Log -Tail 0 -Wait -Encoding UTF8 | ForEach-Object {
    $line = ""
    # 旧日志格式：[CHAT] <名字> 内容
    if ($_ -match '\[CHAT\]\s*(.+)$') { $line = $Matches[1].Trim() }
    # 1.19+ 普通聊天：[Server thread/INFO]: <The_Mountain233> 内容
    elseif ($_ -match ': (<[^>]{1,32}>\s*.+)$') { $line = $Matches[1].Trim() }
    # /say 出来的行：[Server thread/INFO]: [Hikari] 内容
    elseif ($_ -match ': (\[[^\]]{1,32}\]\s*.+)$') { $line = $Matches[1].Trim() }
    if ($line) {
      $b = @{ line = $line } | ConvertTo-Json -Compress
      try {
        $bytes = [Text.Encoding]::UTF8.GetBytes($b)
        Invoke-RestMethod $Url -Method Post -Body $bytes -ContentType 'application/json; charset=utf-8' -TimeoutSec 5 | Out-Null
      } catch {
        # 发不出去就在窗口里喊一声：多半是 $Url 还写着 127.0.0.1（那是本机，不是 AstrBot 那台）
        Write-Host ("[发送失败] " + $Url + "  " + $_.Exception.Message)
      }
    }
  }
  Start-Sleep 2
}
