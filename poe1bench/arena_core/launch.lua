-- The same headless API paths supplied by the Windows reference runner.
local source = assert(os.getenv("POB_SOURCE"))
PROBE_SOURCE_COMMIT = assert(os.getenv("POB_SOURCE_COMMIT"))
PROBE_OUTPUT_DIR = assert(os.getenv("POB_EVIDENCE_OUTPUT"))
local original_dofile = dofile
function dofile(path)
    local result = original_dofile(path)
    if path == "_SimpleGraphic.def.lua" then
        function GetScriptPath() return source .. "/src" end
        function GetRuntimePath() return source .. "/runtime" end
        function GetUserPath() return PROBE_OUTPUT_DIR .. "/state" end
        function GetWorkDir() return source .. "/src" end
    end
    return result
end
dofile(assert(os.getenv("POB_READ_SCRIPT")))
