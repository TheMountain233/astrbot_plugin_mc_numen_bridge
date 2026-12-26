' 双击后无窗口运行 mc-chat.ps1（出错也看不到，先试 .bat 确认能跑）
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & fso.GetParentFolderName(WScript.ScriptFullName) & "\mc-chat.ps1""", 0, False
