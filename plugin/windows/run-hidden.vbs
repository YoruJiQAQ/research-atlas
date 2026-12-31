Option Explicit
' Research Atlas — Silent Zero-Console-Flash Windows Runner
' Usage:
'   wscript.exe //B //Nologo run-hidden.vbs reconcile
'   wscript.exe //B //Nologo run-hidden.vbs serve

Dim fso, shell, scriptDir, pluginDir, repoRoot, backendDir, pyExe
Dim localAppData, atlasHome, logFile, mode, cmd, waitForExit

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
pluginDir = fso.GetParentFolderName(scriptDir)
repoRoot = fso.GetParentFolderName(pluginDir)
backendDir = fso.BuildPath(repoRoot, "backend")
pyExe = fso.BuildPath(backendDir, ".venv\Scripts\python.exe")

If Not fso.FileExists(pyExe) Then
  WScript.Quit 1
End If

localAppData = shell.ExpandEnvironmentStrings("%LOCALAPPDATA%")
atlasHome = fso.BuildPath(localAppData, "ResearchAtlas")
If Not fso.FolderExists(atlasHome) Then
  fso.CreateFolder atlasHome
End If

mode = "reconcile"
If WScript.Arguments.Count >= 1 Then
  mode = LCase(Trim(WScript.Arguments(0)))
End If

shell.Environment("Process")("PYTHONUTF8") = "1"
shell.Environment("Process")("PYTHONIOENCODING") = "utf-8"
shell.Environment("Process")("OPENBLAS_NUM_THREADS") = "1"
shell.Environment("Process")("OMP_NUM_THREADS") = "1"
shell.Environment("Process")("MKL_NUM_THREADS") = "1"
shell.CurrentDirectory = backendDir

If mode = "serve" Then
  logFile = fso.BuildPath(atlasHome, "server.log")
  cmd = "cmd.exe /c """"" & pyExe & """ -m research_atlas.cli serve --host 127.0.0.1 --port 8765 >> """ & logFile & """ 2>&1"""
  waitForExit = False
Else
  logFile = fso.BuildPath(atlasHome, "reconcile-last.log")
  cmd = "cmd.exe /c """"" & pyExe & """ -m research_atlas.cli reconcile --export-map --json > """ & logFile & """ 2>&1"""
  waitForExit = True
End If

' WindowStyle = 0 -> completely hidden (zero console flash)
shell.Run cmd, 0, waitForExit
