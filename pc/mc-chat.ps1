# MC 公屏监听脚本（由 AI 生成）
# 用法：把本脚本放到 Minecraft 版本的根目录（与 logs\latest.log 同一层），
#       双击 双击启动.bat 启动；它会持续跟踪日志并把 [CHAT] 行 POST 给 AstrBot。
# 发送地址：见脚本里的 $Url，按你的实际情况改 IP / 端口。

try {
  [Console]::OutputEncoding = [Text.Encoding]::UTF8
  $OutputEncoding = [Text.Encoding]::UTF8
} catch {}
$ErrorActionPreference = "SilentlyContinue"
$Url = "http://127.0.0.1:8766/mc/chat"   # <-- 改成 AstrBot 所在机器的 IP:端口
$Token = ""                              # <-- 如插件设置了 chat_listen_token，填在这里（留空则不带鉴权头）

$Log = Join-Path $PSScriptRoot "logs\latest.log"
if (-not (Test-Path -LiteralPath $Log)) {
  $up = Split-Path $PSScriptRoot -Parent
  $cand = Join-Path $up "logs\latest.log"
  if (Test-Path -LiteralPath $cand) { $Log = $cand }
}

Write-Host "MC 公屏桥已启动，发送到 $Url"
Write-Host "日志：$Log"

$Headers = @{}
if ($Token) { $Headers['X-Bridge-Token'] = $Token }

while ($true) {
  if (-not (Test-Path -LiteralPath $Log)) { Start-Sleep 5; continue }
  Get-Content -LiteralPath $Log -Tail 0 -Wait -Encoding UTF8 | ForEach-Object {
    if ($_ -match '\[CHAT\]\s*(.+)$') {
      $line = $Matches[1].Trim()
      if ($line) {
        $b = @{ line = $line } | ConvertTo-Json -Compress
        try {
          $bytes = [Text.Encoding]::UTF8.GetBytes($b)
          Invoke-RestMethod $Url -Method Post -Headers $Headers -Body $bytes -ContentType 'application/json; charset=utf-8' -TimeoutSec 5 | Out-Null
        } catch {}
      }
    }
  }
  Start-Sleep 2
}
