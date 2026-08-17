Set WshShell = CreateObject("WScript.Shell")
Set FSO = CreateObject("Scripting.FileSystemObject")
WshShell.CurrentDirectory = FSO.GetParentFolderName(WScript.ScriptFullName)

Dim PythonPath
PythonPath = WshShell.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python\Python311\pythonw.exe"

If Not FSO.FileExists(PythonPath) Then
    PythonPath = "pythonw"
End If

WshShell.Run """" & PythonPath & """ app.py", 0, False
