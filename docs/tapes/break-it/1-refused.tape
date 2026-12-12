# PLAT "Break it on purpose" (PT-221), exercise 1: point staging at an image the platform didn't sign, and watch the refusal
# Records a real run on $APP's staging: it opens and merges a PR in easypeasyops/$APP,
# which Argo CD deploys. Staging only, one exercise at a time.
# Run from the folder that holds your checkouts, $APP's among them:
#   vhs platform/docs/tapes/break-it/1-refused.tape

Output break-it-1-refused.gif
Set Shell bash
Set FontSize 14
Set Width 1280
Set Height 720
Set Framerate 10
Set PlaybackSpeed 10
Set TypingSpeed 20ms
Env APP onboard-demo
Env GIT_PAGER cat
Env GH_PAGER cat

Hide
Type `cd $APP && git switch -q main && git pull -q && clear`
Enter
Show
# The release's linux/arm64 image: the app's own build, but not the release digest its provenance names.
Type `rel=$(gh release view -R easypeasyops/$APP --json body -q .body | grep -oE 'sha256:[0-9a-f]{64}' | head -1)`
Enter
Type `tok=$(curl -s "https://ghcr.io/token?scope=repository:easypeasyops/$APP/$APP:pull" | jq -r .token)`
Enter
Type `arm=$(curl -s -H "Authorization: Bearer $tok" -H 'Accept: application/vnd.oci.image.index.v1+json' https://ghcr.io/v2/easypeasyops/$APP/$APP/manifests/$rel | jq -r '.manifests[] | select(.platform.architecture == "arm64") | .digest'); unset tok; echo "release $rel, arm64 $arm"`
Enter
Wait+Screen /arm64 sha256/
Type `git switch -q -c break/unsigned-image && sed -i '' "s/^\(  digest:\).*/\1 $arm/" apps/$APP/deploy/envs/staging.yaml && git diff`
Enter
Sleep 2s
Type `git commit -qam "staging: the arm64 image instead of the release" && git push -q -u origin HEAD 2>/dev/null && gh pr create --fill 2>/dev/null`
Enter
Wait+Screen /pull\/\d+/
Type `gh pr merge --auto --squash --delete-branch 2>/dev/null; until [[ $(gh pr view --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; git switch -q main; git pull -q; echo "merged at $(date +%T)"`
Enter
Wait+Screen@30m /merged at \d/
Type `SECONDS=0; until kubectl --context kind-shortly -n argocd get application $APP-staging -o jsonpath='{.status.operationState.message}' | grep -q denied; do sleep 5; done; echo "refused ${SECONDS}s after the merge"`
Enter
Wait+Screen@15m /refused \d+s after/
Type `kubectl --context kind-shortly -n argocd get application $APP-staging -o jsonpath='{.status.operationState.message}' | fold -w 150; echo`
Enter
Sleep 3s
Type `kubectl --context kind-shortly -n argocd get application $APP-staging`
Enter
Wait+Screen /SYNC STATUS/
Type `kubectl --context kind-shortly -n $APP-staging get pods`
Enter
Sleep 5s
