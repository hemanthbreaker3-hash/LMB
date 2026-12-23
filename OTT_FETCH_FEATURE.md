# /fetch OTT availability and provider artwork

Usage: `/fetch <title>`

1. Shows supported OTT services: JioHotstar, Prime Video, MX Player, Voot Kids and Netflix.
2. Selecting a service searches its public catalogue endpoint where available.
3. Results are paginated (five titles per page).
4. Selecting a result fetches poster/backdrop image URLs supplied by that OTT catalogue result or exposed as public image metadata on the selected OTT title page.
5. TMDb is not queried and no substitute artwork is used. If the provider page does not expose public artwork metadata, the bot reports that no images were available.

Provider pages and APIs can change, block automated requests, or require login. Runtime results therefore depend on what each provider publicly exposes.
