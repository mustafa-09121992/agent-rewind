# Reproducible terminal recording script for Charm VHS (https://github.com/charmbracelet/vhs)
# Run: vhs assets/demo.tape
Output assets/demo.gif

Set Shell "bash"
Set FontSize 14
Set Width 960
Set Height 520
Set Theme "Catppuccin Mocha"
Set Padding 18

Type "python3 -m agent_rewind demo"
Enter
Sleep 1.5s

Type "python3 -m agent_rewind runs"
Enter
Sleep 1.8s

Type "python3 -m agent_rewind bench --steps 500"
Enter
Sleep 2.5s
