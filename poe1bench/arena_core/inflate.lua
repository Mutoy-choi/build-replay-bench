-- Supply the desktop Inflate operation while using PoB's own jewel file loader.
-- The upstream headless graphics stub returns an empty string.
local ffi = require("ffi")
ffi.cdef[[
    int uncompress(unsigned char *dest, unsigned long *destLen,
                   const unsigned char *source, unsigned long sourceLen);
]]
local zlib
local function inflate(data)
    if not zlib then
        zlib = ffi.load(ffi.os == "Windows" and (GetRuntimePath() .. "/zlib1.dll") or "z")
    end
    local size = math.max(4096, #data * 2)
    while size <= 256 * 1024 * 1024 do
        local buffer = ffi.new("unsigned char[?]", size)
        local length = ffi.new("unsigned long[1]", size)
        local rc = zlib.uncompress(buffer, length, data, #data)
        if rc == 0 then return ffi.string(buffer, tonumber(length[0])) end
        assert(rc == -5, "Invalid PoB zlib stream, code " .. rc)
        size = size * 2
    end
    error("PoB jewel data exceeded headless inflation bound")
end
local inherited = dofile
function dofile(path)
    local result = inherited(path)
    if path == "_SimpleGraphic.def.lua" then Inflate = inflate end
    return result
end
-- Read the tracked compressed file every time. Disabling the optional disk
-- cache avoids trusting or writing an old .bin inside either user's checkout.
package.preload["Modules.DataJewelFileLoader"] = function()
    local loadFile = inherited("Modules/DataJewelFileLoader.lua")
    return function(kind) return loadFile(kind, false) end
end
