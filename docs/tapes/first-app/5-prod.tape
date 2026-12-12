# PLAT "Your first app: from app-template to prod" (PT-220), step 9: new-app.py prod (the app's digest PR, then the platform prod PR)
# Records a real run: it changes GitHub (and, once merged, the cluster) as the step does.
# Run from the folder that holds your checkouts, platform/ among them:
#   vhs platform/docs/tapes/first-app/5-prod.tape
# APP is the app's name; its repo is easypeasyops/$APP.

Output first-app-5-prod.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 10
Set TypingSpeed 20ms
Env APP onboard-demo

Type "time uv run --script platform/scripts/new-app.py prod $APP"
Enter
Wait+Screen@40m /real\s+\d/
Sleep 3s
