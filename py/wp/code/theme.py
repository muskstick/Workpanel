"""
代码配色（同 C# CodeTheme.cs）：一套颜色就是“每一类文字（关键字、字符串、注释…）是什么颜色”，再加上背景、行号、当前行、选中、
错误标记的颜色。自带三套（浅色、深色、护眼）；用户改过的颜色另外记在 cfg["CodeEditor"]["Colors"] 里（只记和那一套不一样的），
盖在选的那一套上面。

颜色一律写成 "#RRGGBB" 字符串。上色规则（.xshd）里每一种颜色的名字用 category_of 归到一类，再按配色上色。
"""

# 一类颜色：key、界面上的名字、是不是代码里某一类文字的颜色（不是的话是编辑框本身的颜色）、例子
ITEMS = [
    {"key": "Background", "label": "背景", "token": False, "example": ""},
    {"key": "Text", "label": "普通文字", "token": False, "example": "x = y"},
    {"key": "Keyword", "label": "关键字", "token": True, "example": "if、for、return"},
    {"key": "String", "label": "字符串", "token": True, "example": "\"hello\""},
    {"key": "Comment", "label": "注释", "token": True, "example": "# 说明"},
    {"key": "Number", "label": "数字", "token": True, "example": "42、3.14"},
    {"key": "Constant", "label": "常量", "token": True, "example": "true、null、None"},
    {"key": "Type", "label": "类型、类名", "token": True, "example": "int、String"},
    {"key": "Function", "label": "函数、命令", "token": True, "example": "print()、echo"},
    {"key": "Variable", "label": "变量", "token": True, "example": "$HOME、$name"},
    {"key": "Attribute", "label": "属性、键名", "token": True, "example": "name: 、\"key\":"},
    {"key": "Tag", "label": "标签", "token": True, "example": "<div>、[section]"},
    {"key": "Punctuation", "label": "符号、括号", "token": True, "example": "{ } ( ) ; ,"},
    {"key": "Preprocessor", "label": "指令、装饰器", "token": True, "example": "#include、@app"},
    {"key": "Heading", "label": "标题、分节", "token": True, "example": "# 标题"},
    {"key": "Bad", "label": "错误、删掉的行", "token": True, "example": "ERROR、- 删掉"},
    {"key": "Warn", "label": "警告", "token": True, "example": "WARN"},
    {"key": "LineNumber", "label": "行号", "token": False, "example": ""},
    {"key": "CurrentLine", "label": "当前行的底色", "token": False, "example": ""},
    {"key": "Selection", "label": "选中的底色", "token": False, "example": ""},
    {"key": "Error", "label": "语法错误的标记", "token": False, "example": ""},
]

KEYS = [i["key"] for i in ITEMS]
TOKEN_KEYS = {i["key"] for i in ITEMS if i["token"]}

DEFAULT_PRESET = "浅色"
PRESET_NAMES = ["浅色", "深色", "护眼"]

PRESETS = {
    "浅色": {
        "Background": "#FFFFFF", "Text": "#1E2330", "Keyword": "#AF00DB", "String": "#A31515",
        "Comment": "#008000", "Number": "#098658", "Constant": "#0000FF", "Type": "#267F99",
        "Function": "#795E26", "Variable": "#001080", "Attribute": "#0451A5", "Tag": "#800000",
        "Punctuation": "#4B5563", "Preprocessor": "#A0570D", "Heading": "#1F4FB8", "Bad": "#CD3131",
        "Warn": "#B8860B", "LineNumber": "#9AA1AD", "CurrentLine": "#F3F6FC", "Selection": "#CCE0FF",
        "Error": "#E5484D",
    },
    "深色": {
        "Background": "#1E1E1E", "Text": "#D4D4D4", "Keyword": "#C586C0", "String": "#CE9178",
        "Comment": "#6A9955", "Number": "#B5CEA8", "Constant": "#569CD6", "Type": "#4EC9B0",
        "Function": "#DCDCAA", "Variable": "#9CDCFE", "Attribute": "#9CDCFE", "Tag": "#569CD6",
        "Punctuation": "#BBBBBB", "Preprocessor": "#D7BA7D", "Heading": "#569CD6", "Bad": "#F48771",
        "Warn": "#CCA700", "LineNumber": "#858585", "CurrentLine": "#2A2D2E", "Selection": "#264F78",
        "Error": "#F14C4C",
    },
    "护眼": {
        "Background": "#FDF6E3", "Text": "#4A5A60", "Keyword": "#859900", "String": "#2AA198",
        "Comment": "#93A1A1", "Number": "#D33682", "Constant": "#CB4B16", "Type": "#B58900",
        "Function": "#268BD2", "Variable": "#6C71C4", "Attribute": "#2E7DB5", "Tag": "#268BD2",
        "Punctuation": "#657B83", "Preprocessor": "#CB4B16", "Heading": "#268BD2", "Bad": "#DC322F",
        "Warn": "#B58900", "LineNumber": "#93A1A1", "CurrentLine": "#EEE8D5", "Selection": "#DCD3B6",
        "Error": "#DC322F",
    },
}

# cfg["CodeEditor"] 里各项的默认值（同 C# CodeEditorSettings）
DEFAULTS = {"Theme": DEFAULT_PRESET, "Colors": {}, "FontSize": 13, "LineNumbers": True, "WordWrap": False,
            "HighlightLine": True, "CheckSyntax": True, "AskBeforeSaveWithErrors": True}


def preset(name):
    """一套配色里每一类的颜色（#RRGGBB）。不认得的名字当成“浅色”。"""
    return PRESETS.get(name or "", PRESETS[DEFAULT_PRESET])


def try_parse(text):
    """认 #RGB、#RRGGBB（前面的 # 可以不写），返回 "#RRGGBB"；认不出返回 None。"""
    if not isinstance(text, str) or not text.strip():
        return None
    h = text.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c + c for c in h)
    if len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
        return None
    return "#" + h.upper()


def resolve(preset_name, overrides=None):
    """用户现在用的颜色：选的那一套，再盖上用户自己改过的。返回 {类: "#RRGGBB"}。"""
    basis = preset(preset_name)
    result = {}
    for key in KEYS:
        mine = try_parse((overrides or {}).get(key)) if isinstance(overrides, dict) else None
        result[key] = mine or basis[key]
    return result


def settings_of(raw):
    """cfg["CodeEditor"] 收拾成一份能用的设置（拷贝；不改原来的）：缺的补上默认值，坏的换成默认值（同 C# Repair）。"""
    raw = raw if isinstance(raw, dict) else {}
    s = {}
    for key, default in DEFAULTS.items():
        v = raw.get(key)
        s[key] = (dict(default) if isinstance(default, dict) else default) if v is None else v
    repair(s)
    return s


def repair(s):
    """读进来的值可能是旧的、手改坏的：收拾到能用的范围（就地改）。"""
    if not isinstance(s.get("Colors"), dict):
        s["Colors"] = {}
    if s.get("Theme") not in PRESET_NAMES:
        s["Theme"] = DEFAULT_PRESET
    for key in list(s["Colors"]):
        if key not in KEYS or not try_parse(s["Colors"][key]):
            del s["Colors"][key]
        else:
            s["Colors"][key] = try_parse(s["Colors"][key])
    try:
        size = float(s.get("FontSize"))
    except (TypeError, ValueError):
        size = float("nan")
    if not (8 <= size <= 40):
        size = 13
    s["FontSize"] = int(size) if float(size).is_integer() else size
    for key in ("LineNumbers", "WordWrap", "HighlightLine", "CheckSyntax", "AskBeforeSaveWithErrors"):
        if not isinstance(s.get(key), bool):
            s[key] = DEFAULTS[key]
    return s


def category_of(color_name):
    """
    上色规则里一种颜色的名字 → 归到哪一类。自己写的规则（Highlighting 文件夹）直接用类名；
    AvalonEdit 自带的那些规则用它们自己的名字，这里逐个对上。
    """
    if not color_name:
        return "Text"
    if color_name in TOKEN_KEYS or color_name == "Text":
        return color_name
    known = KNOWN.get(color_name)
    if known:
        return known
    if "Comment" in color_name:
        return "Comment"
    if "String" in color_name or "Char" in color_name:
        return "String"
    if "Number" in color_name or "Digit" in color_name:
        return "Number"
    if "Type" in color_name:
        return "Type"
    if "Keyword" in color_name or "Statement" in color_name or "Modifier" in color_name:
        return "Keyword"
    if "Tag" in color_name:
        return "Tag"
    if "Attribute" in color_name:
        return "Attribute"
    return "Text"


KNOWN = {
    # 注释
    "DocComment": "Comment", "BlockQuote": "Comment",
    # 字符串
    "Char": "String", "Character": "String", "Regex": "String", "XmlString": "String",
    "AttributeValue": "String", "Code": "String", "Value": "String", "CData": "String", "AddedText": "String",
    # 数字
    "NumberLiteral": "Number", "Digits": "Number", "DateLiteral": "Number",
    # 常量
    "TrueFalse": "Constant", "NullOrValueKeywords": "Constant", "Bool": "Constant", "Null": "Constant",
    "BooleanConstants": "Constant", "Literals": "Constant", "JavaScriptLiterals": "Constant", "Constants": "Constant",
    "ThisOrBaseReference": "Constant", "This": "Constant", "Entity": "Constant", "EntityReference": "Constant",
    "Entities": "Constant",
    # 类型
    "ValueTypeKeywords": "Type", "ReferenceTypeKeywords": "Type", "TypeKeywords": "Type", "ValueTypes": "Type",
    "ReferenceTypes": "Type", "DataTypes": "Type", "OtherTypes": "Type", "Void": "Type", "Class": "Type",
    # 函数
    "MethodCall": "Function", "MethodName": "Function", "FunctionCall": "Function",
    "JavaScriptGlobalFunctions": "Function", "JavaScriptIntrinsics": "Function", "FunctionKeywords": "Function",
    "Command": "Function",
    # 标签
    "XmlTag": "Tag", "HtmlTag": "Tag", "Tags": "Tag", "ScriptTag": "Tag", "JavaScriptTag": "Tag",
    "JScriptTag": "Tag", "VBScriptTag": "Tag", "UnknownScriptTag": "Tag", "Selector": "Tag",
    "KnownDocTags": "Tag", "ASPSectionStartEndTags": "Tag", "DocType": "Tag", "XmlDeclaration": "Tag",
    # 属性、键名
    "AttributeName": "Attribute", "Attributes": "Attribute", "UnknownAttribute": "Attribute", "FieldName": "Attribute",
    "Property": "Attribute", "JavaDocTags": "Attribute", "CommentTags": "Attribute", "Link": "Attribute",
    "Image": "Attribute", "FileName": "Attribute",
    # 符号
    "Punctuation": "Punctuation", "Operators": "Punctuation", "Slash": "Punctuation", "Assignment": "Punctuation",
    "CurlyBraces": "Punctuation", "Colon": "Punctuation", "XmlPunctuation": "Punctuation", "LineBreak": "Punctuation",
    "StringInterpolation": "Punctuation",
    # 指令
    "Preprocessor": "Preprocessor", "ASPSection": "Preprocessor",
    # 标题
    "Heading": "Heading", "Heading1": "Heading", "Heading2": "Heading", "Heading3": "Heading",
    "Heading4": "Heading", "Heading5": "Heading", "Heading6": "Heading", "Header": "Heading", "Position": "Heading",
    # 错误
    "RemovedText": "Bad", "BrokenEntity": "Bad",
    # 普通文字
    "UnchangedText": "Text", "Emphasis": "Text", "StrongEmphasis": "Text",
    # 关键字
    "Keywords": "Keyword", "GotoKeywords": "Keyword", "ContextKeywords": "Keyword", "ExceptionKeywords": "Keyword",
    "CheckedKeyword": "Keyword", "UnsafeKeywords": "Keyword", "OperatorKeywords": "Keyword",
    "ParameterModifiers": "Keyword", "Modifiers": "Keyword", "Visibility": "Keyword", "NamespaceKeywords": "Keyword",
    "GetSetAddRemove": "Keyword", "SemanticKeywords": "Keyword", "JavaScriptKeyWords": "Keyword",
    "CompoundKeywords": "Keyword", "Namespace": "Keyword", "Friend": "Keyword", "LoopKeywords": "Keyword",
    "JumpKeywords": "Keyword", "ExceptionHandling": "Keyword", "ControlFlow": "Keyword", "AccessKeywords": "Keyword",
    "SelectionStatements": "Keyword", "IterationStatements": "Keyword", "ExceptionHandlingStatements": "Keyword",
    "JumpStatements": "Keyword", "AccessModifiers": "Keyword", "Package": "Keyword", "ControlStatements": "Keyword",
}
