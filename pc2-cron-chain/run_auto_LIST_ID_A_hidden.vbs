' Hidden launcher for the LIST_ID_A Delinquent Dialer weekday auto-send.
' Task Scheduler runs: wscript.exe //B run_auto_LIST_ID_A_hidden.vbs
' No console window. For a visible check, use run_auto_LIST_ID_A.bat --check-only
' (or --no-email, only after Owner says so).
Option Explicit
Dim sh, fso, root, pyw, script, cmd, rc
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
root = fso.GetParentFolderName(WScript.ScriptFullName)
pyw = "C:\Users\<user>\AppData\Local\Programs\Python\Python314\pythonw.exe"
script = root & "\auto_LIST_ID_A.py"
If Not fso.FileExists(pyw) Then
  WScript.Quit 1
End If
If Not fso.FileExists(script) Then
  WScript.Quit 1
End If
sh.CurrentDirectory = root
cmd = """" & pyw & """ """ & script & """"
rc = sh.Run(cmd, 0, True)
WScript.Quit rc
