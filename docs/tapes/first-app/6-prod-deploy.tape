# PLAT "Your first app: from app-template to prod" (PT-220), step 9: once the prod PR is merged (by Emrah), Argo CD deploys prod and it answers
# Records a real run: it changes GitHub (and, once merged, the cluster) as the step does.
# Run from the folder that holds your checkouts, platform/ among them:
#   vhs platform/docs/tapes/first-app/6-prod-deploy.tape
# APP is the app's name; its repo is easypeasyops/$APP.

Output first-app-6-prod-deploy.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 10
Set TypingSpeed 20ms
Env APP onboard-demo

Type "pr=$(gh pr list -R easypeasyops/platform --head apps-$APP-prod --state all --json url -q '.[0].url'); echo $pr"
Enter
Type "until [[ $(gh pr view $pr --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; SECONDS=0"
Enter
Type `until curl -sf http://$APP.localhost:8080/healthz; do sleep 5; done; echo; echo "answering ${SECONDS}s after the merge"`
Enter
Wait+Screen@20m /answering \d+s after/
Type "kubectl --context kind-shortly -n argocd get application $APP-prod"
Enter
Wait+Screen@30s /SYNC STATUS|Synced|OutOfSync/
Sleep 3s
