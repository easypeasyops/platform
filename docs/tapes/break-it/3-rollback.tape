# PLAT "Break it on purpose" (PT-221), exercise 3: roll staging back to 0.1.0 (Roll back a release)
# Records a real run on $APP's staging: it opens and merges a PR in easypeasyops/$APP,
# which Argo CD deploys. Staging only, one exercise at a time.
# Run from the folder that holds your checkouts, $APP's among them:
#   vhs platform/docs/tapes/break-it/3-rollback.tape

Output break-it-3-rollback.gif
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
Type `old=$(gh release view $APP/v0.1.0 -R easypeasyops/$APP --json body -q .body | grep -oE 'sha256:[0-9a-f]{64}' | head -1); echo $old`
Enter
Wait+Screen /sha256:[0-9a-f]{64}/
Type `git switch -q -c rollback/staging-0.1.0 && sed -i '' "s/^\(  digest:\).*/\1 $old # $APP v0.1.0, rolled back/" apps/$APP/deploy/envs/staging.yaml && git diff`
Enter
Sleep 2s
Type `git commit -qam "Roll $APP staging back to 0.1.0" && git push -q -u origin HEAD 2>/dev/null && gh pr create --fill 2>/dev/null`
Enter
Wait+Screen /pull\/\d+/
Type `gh pr merge --auto --squash --delete-branch 2>/dev/null; until [[ $(gh pr view --json state -q .state 2>/dev/null) == MERGED ]]; do sleep 10; done; git switch -q main; git pull -q; echo "merged at $(date +%T)"`
Enter
Wait+Screen@30m /merged at \d/
Type `SECONDS=0; until kubectl --context kind-shortly -n argocd get application $APP-staging -o jsonpath='{.status.sync.status} {.status.health.status}' | grep -q '^Synced Healthy'; do sleep 5; done; echo "Synced and Healthy ${SECONDS}s after the merge"`
Enter
Wait+Screen@15m /Synced and Healthy \d+s/
Type `kubectl --context kind-shortly -n $APP-staging get pods --field-selector=status.phase=Running -o custom-columns='POD:.metadata.name,READY:.status.containerStatuses[0].ready,IMAGE:.status.containerStatuses[0].imageID'`
Enter
Sleep 3s
Type `kubectl --context kind-shortly -n argocd get application $APP-staging`
Enter
Wait+Screen /SYNC STATUS/
Sleep 3s
