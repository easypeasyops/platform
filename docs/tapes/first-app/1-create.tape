# PLAT "Your first app: from app-template to prod" (PT-220), step 1-5: new-app.py create
# Records a real run: it changes GitHub (and, once merged, the cluster) as the step does.
# Run from the folder that holds your checkouts, platform/ among them:
#   vhs platform/docs/tapes/first-app/1-create.tape
# APP is the app's name; its repo is easypeasyops/$APP.

Output first-app-1-create.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 2
Set TypingSpeed 20ms
Env APP onboard-demo

Type "time uv run --script platform/scripts/new-app.py create $APP --lang python"
Enter
Wait+Screen@10m /real\s+\d/
Sleep 3s
