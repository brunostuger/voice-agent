# img

The two pins on the job card's map. Google fetches them from this site when it draws a map (see `src/towdemo/maps.py`), so they have to be public. Google remembers a pin's picture: after changing one, raise its `v` number in `maps.py`.

| File | What it is |
|---|---|
| `map-car.png` | A green pin with a car: where the car broke down. |
| `map-flag.png` | A white pin with a checkered flag: where the tow ends. |

Drawn for this project. They're 56 by 72 pixels because Google takes at most 4,096 pixels per pin, and they show at half that size so they stay sharp on phone screens.
