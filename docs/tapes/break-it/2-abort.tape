# PLAT "Break it on purpose" (PT-221), exercise 2: ship release 0.2.0 to staging with the canary on, and watch the analysis abort it
# Records a real run on $APP's staging: it opens and merges a PR in easypeasyops/$APP,
# which Argo CD deploys. Staging only, one exercise at a time.
# Run from the folder that holds your checkouts, $APP's among them:
#   vhs platform/docs/tapes/break-it/2-abort.tape

Output break-it-2-abort.gif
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
Type `new=$(gh release view $APP/v0.2.0 -R easypeasyops/$APP --json body -q .body | grep -oE 'sha256:[0-9a-f]{64}' | head -1); echo $new`
Enter
Wait+Screen /sha256:[0-9a-f]{64}/
Type `git switch -q -c break/deploy-0.2.0 && sed -i '' "s/^\(  digest:\).*/\1 $new # $APP v0.2.0/" apps/$APP/deploy/envs/staging.yaml && git diff`
Enter
Sleep 2s
Type `git commit -qam "Deploy $APP 0.2.0 to staging" && git push -q -u origin HEAD 2>/dev/null && gh pr create --fill 2>/dev/null`
Enter
Wait+Screen /pull\/\d+/
Type `gh pr merge --auto --squash --delete-branch 2>/dev/null; until [[ $(gh pr view --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; git switch -q main; git pull -q; echo "merged at $(date +%T)"`
Enter
Wait+Screen@30m /merged at \d/
Type `SECONDS=0; until [[ $(kubectl --context kind-shortly -n $APP-staging get rollout $APP -o jsonpath='{.status.abort}' 2>/dev/null) == true ]]; do kubectl --context kind-shortly -n $APP-staging get rollout $APP --no-headers 2>/dev/null; sleep 15; done; echo "aborted ${SECONDS}s after the merge"`
Enter
Wait+Screen@20m /aborted \d+s after/
Type `kubectl --context kind-shortly -n $APP-staging get analysisruns --sort-by=.metadata.creationTimestamp`
Enter
Sleep 3s
Type `run=$(kubectl --context kind-shortly -n $APP-staging get analysisruns --sort-by=.metadata.creationTimestamp -o name | tail -1); kubectl --context kind-shortly -n $APP-staging get $run -o jsonpath='{.status.message}{"\n"}{range .status.metricResults[*]}{.name}: {.phase} {.measurements[-1:].value}{"\n"}{end}'`
Enter
Wait+Screen /error-ratio: \w+/
Type `kubectl --context kind-shortly -n $APP-staging get httproute $APP -o jsonpath='{range .spec.rules[0].backendRefs[*]}{.name}={.weight}{" "}{end}{"\n"}'`
Enter
Sleep 3s
Type `kubectl --context kind-shortly -n argocd get application $APP-staging`
Enter
Wait+Screen /SYNC STATUS/
Sleep 4s
