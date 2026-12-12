# PLAT "Your first app: from app-template to prod" (PT-220), step 5: the first release builds, scans, pushes and signs the image
# Records a real run: it changes GitHub (and, once merged, the cluster) as the step does.
# Run from the folder that holds your checkouts, platform/ among them:
#   vhs platform/docs/tapes/first-app/2-release.tape
# APP is the app's name; its repo is easypeasyops/$APP.

Output first-app-2-release.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 10
Set TypingSpeed 20ms
Env APP onboard-demo

Type "run=$(gh run list -R easypeasyops/$APP --workflow release.yml -L 1 --json databaseId -q '.[0].databaseId')"
Enter
Type "time gh run watch $run -R easypeasyops/$APP --exit-status --interval 10"
Enter
Wait+Screen@30m /real\s+\d/
Type `gh release view -R easypeasyops/$APP --json tagName,body -q '.tagName, (.body | capture("(?<d>sha256:[0-9a-f]{64})").d)'`
Enter
Wait+Screen@30s /sha256:[0-9a-f]{64}/
Sleep 3s
