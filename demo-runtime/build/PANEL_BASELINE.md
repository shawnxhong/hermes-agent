# Dragonfly desktop panel baseline

The source installer uses the public materials release `ubuntu-demo-materials-20261112.2`
and the four existing model locks. The CLI panel patch is applied during CLI
role assembly. Its output hashes cover the two changed application files. The
new collector has its own role source checksum. The Compose CLI environment
enables collection only in the voice entrypoint. The reporter reads image IDs,
project identity and required roles from the freshly built runtime.

## Desktop operation

Run `hermes-box-voice start` after desktop login. To reconnect, run it again
from a terminal; Ctrl+L redraws and Ctrl+P then Ctrl+Q detaches. Desktop
commands use the selected installation prefix. Systemd links the generated
PROJECT-panel-feedback.service as part of activation. A streaming or batch
reply keeps the four buttons enabled until output completes or is interrupted.

| User-visible state | Panel operation | Blue strip |
|---|---|---|
| Starting or unavailable | loading-start | Slow breathing |
| Ready to receive input | loading-finished | Steady |
| Recording, transcribing, queued, reasoning, tools, waiting for TTS or speaking | task/start on first activity | Fast flashing |
| Last active turn ends or is cancelled | task/finish | Steady |

Edit `runtime/config/panel-feedback.yaml` to change the mapping. The service
reloads valid edits automatically. `travel` is the fixed hardware slot for any
task. The travel icon also spins on the small screen. The task subject, active
scene and skills do not participate in selecting the LED effect.

Check `hermes-panel-feedback status`, and compare the timestamps and panel
responses in `~/.local/state/hermes-panel-feedback/panel-calls.jsonl`.
After runtime startup verify `button_control_ready`, the actual panel API
response and the touch action on the physical screen.

## Upgrade a stopped 1112.2 installation

1. Build and provision the new release in a **different prefix and project**,
   using the existing private bindings and the verified materials/models if
   available. Omit `--install-commands` during staging. Keep the old checkout,
   images and runtime. Set OLD to the previous runtime containing control.json
   and NEW to the new runtime containing install-provenance.json.
2. Finish any voice turn and pending mail. Back up persistent data and the
   previous desktop unit enablement. Run `hermes-box-voice stop`. For a stock
   source install run `hermes-box-runtime shutdown`. For a site-managed
   production installation stop its production, media, quiet and panel user
   units and disable its old autostart before selecting the replacement.
   Confirm its Compose project has no running containers.
3. From the new checkout run the command below. It journals the previous
   selectors, installs the new launchers and connects the new runtime to the
   existing state, gateway-state and work directories. Both releases now use
   the same persistent history and credentials. Keep their writers exclusive.
   If interrupted, repeat the same select or restore operation.

   ```sh
   python3 demo-runtime/build/switch_install.py select --old "$OLD" --new "$NEW"
   hermes-box-voice start
   ```

4. Test a direct voice question without selecting a scene, a keyboard request,
   the four screen buttons while TTS is speaking, and detach/reattach.
   Following a reboot, start the selected voice runtime from the desktop again.
   Confirm the old project stays stopped. For a customized mapping, validate
   the old version 2 YAML with the new utility before copying it to NEW/config.
5. To roll back, finish active work, stop the new voice CLI, run
   `hermes-box-runtime shutdown`, then run the command below. Restore the old
   deployment's previous desktop unit enablement and start it normally.

   ```sh
   python3 demo-runtime/build/switch_install.py restore --old "$OLD" --new "$NEW"
   ```

## Release acceptance

Build from a new remote checkout and fresh Docker store with the public
materials and no prior Hermes product images. Keep the seven stage receipts
and verify all four model directories. From the built CLI image run
`image_smoke.py` from `demo-runtime/host/panel-feedback` using the built Python
environment, a temporary HERMES_HOME and PYTHONPATH=/opt/hermes/app. The test
covers streamed and whole-file TTS and all four toggle requests using a
stoppable test audio device. On an Intel desktop with the required EC and
panel, also test the actual speaker, physical buttons, LED sequence, reboot and
upgrade/restore. Record the exact commit for each check before tagging.
