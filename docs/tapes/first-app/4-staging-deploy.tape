# PLAT "Your first app: from app-template to prod" (PT-220), steps 7-8: the platform PR merges, Argo CD deploys staging, it answers
# Records a real run: it changes GitHub (and, once merged, the cluster) as the step does.
# Run from the folder that holds your checkouts, platform/ among them:
#   vhs platform/docs/tapes/first-app/4-staging-deploy.tape
# APP is the app's name; its repo is easypeasyops/$APP.

Output first-app-4-staging-deploy.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 10
Set TypingSpeed 20ms
Env APP onboard-demo

Type "pr=$(gh pr list -R easypeasyops/platform --head apps-$APP-staging --state all --json url -q '.[0].url'); echo $pr"
Enter
Type `SECONDS=0; until [[ $(gh pr view $pr --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; echo "merged after ${SECONDS}s"`
Enter
Wait+Screen@40m /merged after \d+s/
Type `SECONDS=0; until curl -sf http://staging.$APP.localhost:8080/healthz; do sleep 5; done; echo; echo "answering ${SECONDS}s after the merge"`
Enter
Wait+Screen@20m /answering \d+s after/
Type "kubectl --context kind-shortly -n argocd get application $APP-staging"
Enter
Wait+Screen@30s /SYNC STATUS|Synced|OutOfSync/
Sleep 3s
