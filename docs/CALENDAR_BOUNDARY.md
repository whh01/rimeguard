# 节气日期的跨年边界复核

[W43](PREDICTION_REVIEW.md) 指向万象 `wanxiang/shijian.lua` 第 2896 行。初读时，按现代年份构造的日期都能匹配，初判为误报。用可表示早期公历的模拟时钟实际调用原文件的 `/day` 分支后，确认有条件地发生 nil 访问，因此保留告警。

## 触发过程

1. 令当前日期为公元 1000 年 1 月 2 日。第 913 行同时枚举 999 年和 1000 年起算的节气。
2. 第 181–211 行生成带时刻的文本。第 795 行去除前导空白，截取前 10 个字节。三位年份的日期只有 9 字节，最后多出一个空格。
3. 第 915 行比较去掉连字符后的字符串。按字典序，`"9990316 "` 大于 `"10000102"`。排序后第一条是 `"春分 999-03-16 "`。
4. 第 2895 行要求日期结尾是数字。末尾的空格使匹配返回 nil。第 2896 行在 nil 上调用 `gsub`。

这是日期表示范围和排序共同引起的边界条件。插件没有直接接收用户指定的年份，这条路径读取宿主时钟。在只考虑现代时钟的部署中，可把 W43 视为剩余的一个保守告警。未在真实输入法进程中测试。

## 复现与对照

使用[评测说明](EVALUATION.md)中的万象快照。原文件 SHA-256 为 `e10810d2700ae6446a54bc1e74d228a88be478bd51b391cc6b99c0a1c30857c1`。下面的代码独立于分析器和评分过程，仅用于复核这个已检查的文件。将代码保存为临时文件，用 `TZ=UTC lua check.lua` 在仓库根目录运行。不要替换成未审查的脚本。

本机的 `os.time(t)` 不接受 1900 年以前的日期。在 UTC 下，模拟时钟利用公历每 400 年重复的规律，把早期年份平移三个周期后换算回秒数。原有 `os.date`、节气计算、缓存、排序、匹配和日期处理代码均未修改。无须改变系统时间。

```lua
local path = "benchmarks/real_world/rime_wanxiang/lua/wanxiang/shijian.lua"
local function utc(t)
    if t.year >= 1900 then return os.time(t) end
    t.year = t.year + 1200
    local seconds = os.time(t) - 3 * 146097 * 86400
    t.year = t.year - 1200
    return seconds
end

for _, y in ipairs({1000, 1001, 1970, 2026}) do
    local now = utc{year=y, month=1, day=2, hour=12}
    local env = {
        os = {time=function(t) if t then return utc(t) end return now end,
              date=os.date, difftime=os.difftime},
        math=math, string=string, table=table, ipairs=ipairs, pairs=pairs,
        tonumber=tonumber, tostring=tostring, type=type, setmetatable=setmetatable,
        select=select, next=next, utf8=utf8, pcall=pcall,
        Set=function() return 0 end, Candidate=function() return {} end,
        yield=function() end
    }
    local translate = assert(loadfile(path, "t", env))()
    local list = {size=1, get_value_at=function() return {value="/"} end}
    local seg = {tags=0, start=0, _end=4}
    local context = {composition={back=function() return seg end}}
    local config = {get_list=function() return list end}
    local engine = {context=context, schema={config=config}}
    local ok, err = pcall(translate, "/day", seg, {engine=engine})
    local date = os.date("%Y%m%d", now)
    local first = env.GetNowTimeJq(date)[1]
    print(date, "[" .. first .. "]", ok, err)
    if y == 1000 then
        assert(not ok and tostring(err):find("2896") and first:sub(-1) == " ")
    else
        assert(ok and first:match("(%d+-%d+-%d+)$"))
    end
end
```

在 Lua 5.3、5.4、5.5 中复测，1000 年的调用均在第 2896 行报错，1001、1970、2026 年的对照调用均成功。该实验验证一个可达条件，不代表现代年份发生此错误的频率。
