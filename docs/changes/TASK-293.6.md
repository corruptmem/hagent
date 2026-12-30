- The chat of an agent has a new panel `/history`. It lists the versions of
  the definition with time, cause and person, shows the fields that differ
  between two versions with each permission marked, and restores a version.
- Settings has a new page General > History. It lists the settings changes
  and goes back to the state before one. A restore never changes an API key.
- Each restore asks first and names each permission that comes back and each
  one that goes away. When the state changed in the meantime, the app
  refuses the restore (`base_version`, and the new `base_id` of
  `POST api/settings/history/{id}/restore`), and the dialog asks again.
