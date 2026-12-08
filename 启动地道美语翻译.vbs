Option Explicit
Dim shell, fso, scriptDir, userProfile, pythonwPath, mainPyPath, cmd, candidates, p
Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
userProfile = shell.ExpandEnvironmentStrings("%USERPROFILE%")

candidates = Array( _
    userProfile & "\miniconda3\envs\translation\pythonw.exe", _
    userProfile & "\anaconda3\envs\translation\pythonw.exe", _
    scriptDir & "\.venv\Scripts\pythonw.exe" _
)

pythonwPath = "pythonw.exe"
For Each p In candidates
    If fso.FileExists(p) Then
        pythonwPath = p
        Exit For
    End If
Next

mainPyPath = fso.BuildPath(scriptDir, "main.py")
shell.CurrentDirectory = scriptDir
cmd = """" & pythonwPath & """ """ & mainPyPath & """"
shell.Run cmd, 0, False
