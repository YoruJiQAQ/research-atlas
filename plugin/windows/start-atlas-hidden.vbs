Option Explicit
' Research Atlas — Silent Dashboard Server Launcher & Browser Opener
' Starts FastAPI server on 127.0.0.1:8765 hidden (WindowStyle = 0) if not already running,
' waits until /api/health responds, and opens http://127.0.0.1:8765 in the default browser.

Dim fso, shell, scriptDir, runnerVbs, apiBase, healthUrl, openBrowser, i

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
runnerVbs = fso.BuildPath(scriptDir, "run-hidden.vbs")
apiBase = "http://127.0.0.1:8765"
healthUrl = apiBase & "/api/health"
openBrowser = True

For i = 0 To WScript.Arguments.Count - 1
  If LCase(WScript.Arguments(i)) = "--no-browser" Then
    openBrowser = False
  End If
Next

Function IsHealthy(url)
  On Error Resume Next
  Dim xhr
  Set xhr = CreateObject("MSXML2.ServerXMLHTTP.6.0")
  xhr.setTimeouts 300, 300, 400, 500
  xhr.Open "GET", url, False
  xhr.Send
  If Err.Number = 0 And xhr.Status >= 200 And xhr.Status < 300 Then
    IsHealthy = True
  Else
    IsHealthy = False
  End If
  Err.Clear
  On Error GoTo 0
End Function

If Not IsHealthy(healthUrl) Then
  If fso.FileExists(runnerVbs) Then
    shell.Run "wscript.exe //B //Nologo """ & runnerVbs & """ serve", 0, False
    For i = 1 To 20
      WScript.Sleep 250
      If IsHealthy(healthUrl) Then Exit For
    Next
  End If
End If

If openBrowser Then
  shell.Run apiBase, 1, False
End If
