- Machine versions: retention keeps at most 50 definition-change versions
  (setting `versions_definition`) and removes the oldest first. Before, many
  definition changes filled the version disk cap, and each new version then
  failed with `too_large`. When the versions that the cap keeps fill it, the
  versions panel shows "Cap full" with the cause (TASK-237).
