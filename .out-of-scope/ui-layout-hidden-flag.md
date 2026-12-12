# The UI layout's hidden flag

The plugin ignores the `hidden` flag that the Homebridge UI keeps in its room layout. Hidden
tiles in the UI are listed, read and switched by Hermes like any other accessory. To keep an
accessory away from Hermes, use the accessory filter (`accessory_denylist`, or
`accessory_allowlist`).

## What the flag is

In homebridge-config-ui-x 5.29 the flag is a display preference of one UI user:

- A layout entry can carry `hidden: true` (`ui/src/app/core/accessories/accessories.interfaces.ts`).
  The UI sets it from an accessory's info dialog and saves it in the layout of the user who is
  logged in.
- The Accessories page leaves hidden tiles out while its "hide hidden" toggle is on, which is
  the default (`ui/src/app/modules/accessories/accessories.component.ts`, `hideHidden` and
  `shouldDisplayService`). In layout edit mode every tile shows.
- The server never reads it. `GET /api/accessories` and the PUT that sets a value treat a
  hidden accessory like any other. It is not a permission.

## Why this is out of scope

The flag only exists in the layout of the UI user Hermes logs in as. That is normally a
dedicated user that nobody browses the UI with, so a hidden flag there would only be set on
purpose, for Hermes. The accessory filter already does that job, and does it more strongly:
denied accessories are left out of every listing and refused by every tool.

Honouring the flag as well would give the agent two kinds of hidden with different strength.
One refuses the accessory, the other only leaves it out of listings and still lets it be read
and switched by name. That is hard to explain in the skill and easy to get wrong. It would also
need a second word, since **Hidden** in `GLOSSARY.md` means excluded by the accessory filter.

If someone wants a softer "leave out of listings, still reachable by name" setting, it belongs
in the accessory filter as a fourth list with its own name, not in the UI layout.

## Prior requests

- #16: "Decide whether accessories hidden in the UI layout are listed"
