# MC 公屏监听脚本（由 AI 生成）
# 用法：把本脚本放到 Minecraft 版本的根目录（与 logs\latest.log 同一层），
#       双击 双击启动.bat 启动；它会持续跟踪日志并把 [CHAT] 行 POST 给 AstrBot。
# 特性：基于 .NET FileStream + StreamReader 轮询，支持游戏重启日志轮转/截断自动重开；
#       单实例互斥防双开；推送失败带时间戳提示并指数退避，不会逐行卡死队列。

try {
  [Console]::OutputEncoding = [Text.Encoding]::UTF8
  $OutputEncoding = [Text.Encoding]::UTF8
} catch {}

$Url = "http://127.0.0.1:8766/mc/chat"   # <-- 改成 AstrBot 所在机器的 IP:端口
$Token = ""                              # <-- 如插件设置了 chat_listen_token，填在这里（留空则不带鉴权头）

function Write-Log([string]$Msg, [string]$Level = "INFO") {
  $ts = (Get-Date).ToString("HH:mm:ss")
  Write-Host "[$ts][$Level] $Msg"
}

# 单实例互斥（按脚本目录隔离，防止双击隐藏版启动器误开多个实例）
$dirKey = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($PSScriptRoot.ToLowerInvariant())) -replace '[^A-Za-z0-9]', ''
if ($dirKey.Length -gt 32) { $dirKey = $dirKey.Substring(0, 32) }
$mutexCreated = $false
$mutex = New-Object System.Threading.Mutex($true, "Local\MCNumenBridgeChat_$dirKey", [ref]$mutexCreated)
if (-not $mutexCreated) {
  Write-Log "同目录下已有 mc-chat.ps1 正在运行，本次启动自动退出。" "WARN"
  exit 0
}

$Log = Join-Path $PSScriptRoot "logs\latest.log"
if (-not (Test-Path -LiteralPath $Log)) {
  $up = Split-Path $PSScriptRoot -Parent
  $cand = Join-Path $up "logs\latest.log"
  if (Test-Path -LiteralPath $cand) { $Log = $cand }
}

$Headers = @{}
if ($Token) { $Headers['X-Bridge-Token'] = $Token }

Write-Log "MC 公屏桥已启动，目标：$Url（鉴权：$(if ($Token) { '已启用' } else { '未设置' })）"
Write-Log "跟踪日志：$Log"

# 失败退避状态（避免离线时每行日志都同步阻塞等待超时）
$script:FailCount = 0
$script:BackoffSec = 0
$script:NextTryAt = [DateTime]::MinValue
$script:DroppedWhileDown = 0

function Send-ChatLine([string]$Line) {
  $now = Get-Date
  if ($now -lt $script:NextTryAt) {
    $script:DroppedWhileDown++
    return
  }
  $payload = @{ line = $Line } | ConvertTo-Json -Compress
  $bytes = [Text.Encoding]::UTF8.GetBytes($payload)
  try {
    Invoke-RestMethod -Uri $Url -Method Post -Headers $Headers -Body $bytes `
      -ContentType 'application/json; charset=utf-8' -TimeoutSec 2 -ErrorAction Stop | Out-Null
    if ($script:FailCount -gt 0) {
      $dropNote = if ($script:DroppedWhileDown -gt 0) { "（期间跳过 $($script:DroppedWhileDown) 行）" } else { "" }
      Write-Log "已恢复推送到 $Url$dropNote" "OK"
      $script:FailCount = 0
      $script:BackoffSec = 0
      $script:DroppedWhileDown = 0
    }
  } catch {
    $script:FailCount++
    if ($script:BackoffSec -le 0) {
      $script:BackoffSec = 2
    } else {
      $script:BackoffSec = [Math]::Min(30, $script:BackoffSec * 2)
    }
    $script:NextTryAt = (Get-Date).AddSeconds($script:BackoffSec)
    $errMsg = $_.Exception.Message
    if ($errMsg.Length -gt 140) { $errMsg = $errMsg.Substring(0, 140) + "..." }
    Write-Log "推送失败（第 $($script:FailCount) 次）：$errMsg；$($script:BackoffSec)s 后重试" "ERR"
  }
}

function Close-LogReader($fs, $sr) {
  if ($null -ne $sr) { try { $sr.Dispose() } catch {} }
  if ($null -ne $fs) { try { $fs.Dispose() } catch {} }
}

$fs = $null
$sr = $null
$openCreationUtc = [DateTime]::MinValue
$isFirstOpen = $true
$waitingNotified = $false

try {
  while ($true) {
    if ($null -eq $fs) {
      if (-not (Test-Path -LiteralPath $Log)) {
        if (-not $waitingNotified) {
          Write-Log "等待日志文件生成：$Log" "WARN"
          $waitingNotified = $true
        }
        Start-Sleep -Seconds 2
        continue
      }
      try {
        $fi = New-Object System.IO.FileInfo($Log)
        $share = [System.IO.FileShare]::ReadWrite -bor [System.IO.FileShare]::Delete
        $fs = New-Object System.IO.FileStream($Log, [System.IO.FileMode]::Open, [System.IO.FileAccess]::Read, $share)
        if ($isFirstOpen) {
          # 首次启动跳到末尾，不重放历史日志；轮转重开时从头读，不漏新会话首行
          [void]$fs.Seek(0, [System.IO.SeekOrigin]::End)
          $isFirstOpen = $false
        }
        $sr = New-Object System.IO.StreamReader($fs, [Text.Encoding]::UTF8, $true)
        $openCreationUtc = $fi.CreationTimeUtc
        if ($waitingNotified) {
          Write-Log "日志文件已就绪，恢复监听：$Log" "OK"
          $waitingNotified = $false
        }
      } catch {
        Close-LogReader $fs $sr
        $fs = $null; $sr = $null
        Write-Log "打开日志失败：$($_.Exception.Message)，2s 后重试" "ERR"
        Start-Sleep -Seconds 2
        continue
      }
    }

    # 读取所有新追加行
    try {
      while ($null -ne ($rawLine = $sr.ReadLine())) {
        if ($rawLine -match '\[CHAT\]\s*(.+)$') {
          $line = $Matches[1].Trim()
          if ($line) {
            Send-ChatLine $line
          }
        }
      }
    } catch {
      Write-Log "读取日志异常，准备重新打开：$($_.Exception.Message)" "WARN"
      Close-LogReader $fs $sr
      $fs = $null; $sr = $null
      Start-Sleep -Milliseconds 500
      continue
    }

    # 检测日志轮转（删除/重建）或截断（长度小于当前读取位置）
    $needReopen = $false
    if (-not (Test-Path -LiteralPath $Log)) {
      $needReopen = $true
    } else {
      try {
        $curFi = New-Object System.IO.FileInfo($Log)
        if ($curFi.Length -lt $fs.Position -or $curFi.CreationTimeUtc -ne $openCreationUtc) {
          $needReopen = $true
        }
      } catch {
        $needReopen = $true
      }
    }

    if ($needReopen) {
      Write-Log "检测到 latest.log 轮转或截断，重新打开日志..." "INFO"
      Close-LogReader $fs $sr
      $fs = $null; $sr = $null
      Start-Sleep -Milliseconds 300
      continue
    }

    Start-Sleep -Milliseconds 200
  }
} finally {
  Close-LogReader $fs $sr
  if ($null -ne $mutex) {
    try { $mutex.ReleaseMutex() } catch {}
    try { $mutex.Dispose() } catch {}
  }
}
