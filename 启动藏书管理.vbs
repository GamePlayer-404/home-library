Option Explicit
Dim fso, shell, baseDir, pywExe, pyExe, runScript, dataDir, tmpDir, cmd, waitCmd, rc

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

baseDir = fso.GetParentFolderName(WScript.ScriptFullName)
dataDir = baseDir & "\data"
tmpDir = dataDir & "\tmp"
If Not fso.FolderExists(dataDir) Then fso.CreateFolder(dataDir)
If Not fso.FolderExists(tmpDir) Then fso.CreateFolder(tmpDir)

shell.Environment("Process")("TEMP") = tmpDir
shell.Environment("Process")("TMP") = tmpDir

pywExe = baseDir & "\.venv\Scripts\pythonw.exe"
pyExe = baseDir & "\.venv\Scripts\python.exe"
runScript = baseDir & "\run.py"

If Not fso.FileExists(pyExe) Then
    MsgBox "Local Python environment (.venv) not found." & vbCrLf & "Please double-click the .bat launcher first to initialize dependencies.", vbExclamation, "Home Library"
    WScript.Quit 1
End If

If fso.FileExists(pywExe) Then
    cmd = Chr(34) & pywExe & Chr(34) & " " & Chr(34) & runScript & Chr(34) & " --open-browser"
Else
    cmd = Chr(34) & pyExe & Chr(34) & " " & Chr(34) & runScript & Chr(34) & " --open-browser"
End If

shell.CurrentDirectory = baseDir
shell.Run cmd, 0, False

waitCmd = Chr(34) & pyExe & Chr(34) & " " & Chr(34) & runScript & Chr(34) & " --wait-ready"
rc = shell.Run(waitCmd, 0, True)
If rc <> 0 Then
    MsgBox "Home Library failed to start on http://127.0.0.1:8765." & vbCrLf & "Please inspect data\startup.log for details.", vbCritical, "Home Library"
    WScript.Quit 1
End If
