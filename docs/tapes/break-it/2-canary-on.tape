# PLAT "Break it on purpose" (PT-221), exercise 2, before it: turn the canary on in staging
# Records a real run on $APP's staging: it opens and merges a PR in easypeasyops/$APP,
# which Argo CD deploys. Staging only, one exercise at a time.
# Run from the folder that holds your checkouts, $APP's among them:
#   vhs platform/docs/tapes/break-it/2-canary-on.tape

Output break-it-2-canary-on.gif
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
Type `git switch -q -c break/canary-on && printf 'canary:\n  enabled: true\n' >> apps/$APP/deploy/envs/staging.yaml && git diff`
Enter
Sleep 2s
Type `git commit -qam "staging: canary releases on" && git push -q -u origin HEAD 2>/dev/null && gh pr create --fill 2>/dev/null`
Enter
Wait+Screen /pull\/\d+/
Type `gh pr merge --auto --squash --delete-branch 2>/dev/null; until [[ $(gh pr view --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; git switch -q main; git pull -q; echo "merged at $(date +%T)"`
Enter
Wait+Screen@30m /merged at \d/
Type `SECONDS=0; until [[ $(kubectl --context kind-shortly -n $APP-staging get rollout $APP -o jsonpath='{.status.phase}' 2>/dev/null) == Healthy ]]; do sleep 5; done; echo "Rollout Healthy ${SECONDS}s after the merge"`
Enter
Wait+Screen@15m /Rollout Healthy \d+s/
Type `kubectl --context kind-shortly -n $APP-staging get httproute $APP -o jsonpath='{range .spec.rules[0].backendRefs[*]}{.name}={.weight}{" "}{end}{"\n"}'`
Enter
Wait+Screen /-stable=\d+/
Type `kubectl --context kind-shortly -n $APP-staging get rollout,deploy,pods`
Enter
Sleep 3s
Type `kubectl --context kind-shortly -n argocd get application $APP-staging`
Enter
Wait+Screen /SYNC STATUS/
Sleep 3s
