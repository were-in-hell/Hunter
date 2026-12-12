$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$shell = New-Object -ComObject WScript.Shell
$targets = @(
    [Environment]::GetFolderPath('Desktop'),
    (Join-Path ([Environment]::GetFolderPath('StartMenu')) 'Programs')
)
foreach ($dir in $targets) {
    Remove-Item -ErrorAction SilentlyContinue (Join-Path $dir 'Slice.lnk')   # the old name
    $lnk = $shell.CreateShortcut((Join-Path $dir 'Hunter.lnk'))
    $lnk.TargetPath = Join-Path $here '.venv\Scripts\pythonw.exe'
    $lnk.Arguments = '"' + (Join-Path $here 'slice_app.py') + '"'
    $lnk.WorkingDirectory = $here
    $lnk.IconLocation = Join-Path $here 'slice.ico'
    $lnk.Description = 'Download videos or parts of videos into Premiere Pro'
    $lnk.Save()
}
Write-Host '  Shortcuts created.'
