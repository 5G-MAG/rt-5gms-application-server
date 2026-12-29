-- Processing of the content that the Media AS distributes at M4d (TS 26.512 V19.3.0 clause 4.2: "Content is ingested, hosted and distributed by the 5GMSd AS
-- according to a Content Hosting Configuration"; TS 26.501 V19.4.0 clause 5.2.5.1: content processing is described by a Content Preparation Template).
-- implementation choice (the specification is silent, see contentprocessing.py): the replacements of the template are applied, in order, to the text of the
-- manifests (the media types below); every other response is served as it is.
local contentprep = {}

-- The decoded processing is kept by its text: it belongs to a distribution configuration, and the distribution configurations of one Content Hosting
-- Configuration are served at the same path prefix, so the identifier of a location (the session and the path prefix) does not tell one of them from its
-- siblings. id is the name of the location in the configuration file.
local configs = {}
local cjson = nil

function contentprep.cfg(id, json)
    local c = configs[json]
    if c == nil then
        cjson = cjson or require "cjson"
        c = cjson.decode(json)
        configs[json] = c
    end
    return c
end

local manifest_types = {
    ["application/dash+xml"] = true, ["application/x-mpegurl"] = true, ["application/vnd.apple.mpegurl"] = true,
}

function contentprep.is_manifest(content_type)
    if type(content_type) ~= "string" then
        return false
    end
    local base = content_type:match("^%s*([^;%s]+)")
    return base ~= nil and manifest_types[base:lower()] == true
end

-- Replace every occurrence of the plain text find in text
local function replace_all(text, find, replace)
    local out, from = {}, 1
    while true do
        local s, e = text:find(find, from, true)
        if not s then
            out[#out + 1] = text:sub(from)
            break
        end
        out[#out + 1] = text:sub(from, s - 1)
        out[#out + 1] = replace
        from = e + 1
    end
    return table.concat(out)
end

-- The text of a URL in an XML document
local function xml_escape(text)
    return (text:gsub("&", "&amp;"):gsub("<", "&lt;"):gsub(">", "&gt;"):gsub('"', "&quot;"))
end

function contentprep.is_mpd(content_type)
    return type(content_type) == "string" and (content_type:match("^%s*([^;%s]+)") or ""):lower() == "application/dash+xml"
end

-- The manifest of a distribution that is delivered via MBS (see mbs_delivery.py): "the 5GMSd AS modifies the Media Player Entry ... to indicate that content
-- is available either on the MBS Client's local Media Server or on 5GMSd AS" (TS 26.501 clause 5.12.4.1), and the manifest differentiates the two "through
-- different Base URLs in DASH MPDs". implementation choice (the specification is silent, ISO/IEC 23009-1 is not pinned): the MPD gets the base URL of the
-- Media Server in the MBSTF Client (mbs.server) in front of the base URL of the distribution at M4d (mbs.base); when mbs.exclusive is set it has only the
-- first. A BaseURL of the MPD (a child before the first Period) that is relative gets the base URL of the Media Server in front of it, or is replaced by
-- it; one that is absolute names a location that the author of the MPD chose and stays as it is. HLS playlists are not rewritten.
local function is_relative(url)
    return url ~= "" and not url:match("^%a[%w+.-]*:") and not url:match("^/") and not url:match("^%.%.")
end

function contentprep.mbs_rewrite(mbs, content_type, body)
    if not contentprep.is_mpd(content_type) then
        return body
    end
    local start = body:find("<MPD[%s>]")
    if not start then
        return body
    end
    local close = body:find(">", start, true)
    if not close or body:sub(close - 1, close - 1) == "/" then
        return body
    end
    local period = body:find("<Period[%s>/]", close + 1) or (#body + 1)
    local head = body:sub(close + 1, period - 1)
    local tail = body:sub(period)
    local server = xml_escape(mbs.server)
    local found = false
    head = head:gsub("<BaseURL([^>]*)>([^<]*)</BaseURL>", function(attributes, url)
        found = true
        if not is_relative(url) then
            return nil
        end
        local variant = "<BaseURL>" .. xml_escape(mbs.server) .. url .. "</BaseURL>"
        if mbs.exclusive then
            return variant
        end
        return variant .. "<BaseURL" .. attributes .. ">" .. url .. "</BaseURL>"
    end)
    if not found then
        head = "<BaseURL>" .. server .. "</BaseURL>" .. (mbs.exclusive and "" or ("<BaseURL>" .. xml_escape(mbs.base) .. "</BaseURL>")) .. head
    end
    return body:sub(1, close) .. head .. tail
end

-- The body of a response of this type after the processing of the template: the replacements, then the license acquisition URL at the places of an MPD that
-- have the text $LicenseUrl$ (TS 26.512 annex G.3.4: the Packager embeds the URL in the MPD)
function contentprep.process(cfg, content_type, body)
    if not contentprep.is_manifest(content_type) then
        return body
    end
    for _, r in ipairs(cfg.replacements or {}) do
        body = replace_all(body, r[1], r[2])
    end
    if cfg.licenseUrl and contentprep.is_mpd(content_type) then
        body = replace_all(body, "$LicenseUrl$", xml_escape(cfg.licenseUrl))
    end
    if cfg.mbs then
        body = contentprep.mbs_rewrite(cfg.mbs, content_type, body)
    end
    return body
end

-- header_filter_by_lua: a manifest of a 200 response is processed as a whole, so its length is not known before
function contentprep.header_filter(cfg)
    if ngx.status == 200 and contentprep.is_manifest(ngx.header["Content-Type"])
            and (#(cfg.replacements or {}) > 0 or cfg.licenseUrl or cfg.mbs) then
        ngx.ctx.contentprep_buffer = {}
        ngx.header["Content-Length"] = nil
        ngx.header["Content-Encoding"] = nil
        ngx.header["Accept-Ranges"] = nil
        ngx.header["ETag"] = nil
    end
end

-- body_filter_by_lua: collect the chunks and give the processed text with the last one
function contentprep.body_filter(cfg)
    local buffer = ngx.ctx.contentprep_buffer
    if not buffer then
        return
    end
    buffer[#buffer + 1] = ngx.arg[1]
    ngx.arg[1] = nil
    if ngx.arg[2] then
        ngx.arg[1] = contentprep.process(cfg, ngx.header["Content-Type"], table.concat(buffer))
    end
end

return contentprep
