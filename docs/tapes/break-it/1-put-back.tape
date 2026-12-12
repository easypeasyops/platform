# PLAT "Break it on purpose" (PT-221), exercise 1: put the release back
# Records a real run on $APP's staging: it opens and merges a PR in easypeasyops/$APP,
# which Argo CD deploys. Staging only, one exercise at a time.
# Run from the folder that holds your checkouts, $APP's among them:
#   vhs platform/docs/tapes/break-it/1-put-back.tape

Output break-it-1-put-back.gif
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
Type `git switch -q -c break/put-back && git revert --no-edit $(git log -1 --format=%h -- apps/$APP/deploy/envs/staging.yaml) >/dev/null && git show --stat --oneline HEAD | head -3`
Enter
Sleep 2s
Type `git push -q -u origin HEAD 2>/dev/null && gh pr create --fill 2>/dev/null`
Enter
Wait+Screen /pull\/\d+/
Type `gh pr merge --auto --squash --delete-branch 2>/dev/null; until [[ $(gh pr view --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; git switch -q main; git pull -q; echo "merged at $(date +%T)"`
Enter
Wait+Screen@30m /merged at \d/
Type `SECONDS=0; until kubectl --context kind-shortly -n argocd get application $APP-staging -o jsonpath='{.status.sync.status} {.status.health.status} {.status.operationState.phase}' | grep -q '^Synced Healthy Succeeded'; do sleep 5; done; echo "Synced and Healthy ${SECONDS}s after the merge"`
Enter
Wait+Screen@15m /Synced and Healthy \d+s/
Type `kubectl --context kind-shortly -n argocd get application $APP-staging`
Enter
Wait+Screen /SYNC STATUS/
Sleep 3s
