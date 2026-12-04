"""
几种上色规则的自写版：C# 版用的是 AvalonEdit 自带的规则（编在它的 DLL 里，Highlighting 文件夹里没有）：
XML、HTML、PHP、Patch（diff）、VB、XmlDoc（C# 的 /// 文档注释）。这里照着它们的结构（同样的颜色名、同样的 Span 写法）自己写了几份，
所以颜色归类和 C# 版一样；XML、Patch、XmlDoc 的效果和原版基本一致，HTML、PHP、VB 的关键字表短一些。
"""

_NS = 'xmlns="http://icsharpcode.net/sharpdevelop/syntaxdefinition/2008"'

# XML：整个 <…> 是标签的颜色，里面的属性名、属性值另外上色；属性值的引号没关上时，到下一个 < 就算结束
XML = """<?xml version="1.0"?>
<SyntaxDefinition name="XML" XMLNS>
  <Color name="Comment"/>
  <Color name="CData"/>
  <Color name="DocType"/>
  <Color name="XmlDeclaration"/>
  <Color name="XmlTag"/>
  <Color name="AttributeName"/>
  <Color name="AttributeValue"/>
  <Color name="Entity"/>
  <Color name="BrokenEntity"/>
  <RuleSet>
    <Span color="Comment" multiline="true"><Begin>&lt;!--</Begin><End>--&gt;</End></Span>
    <Span color="CData" multiline="true"><Begin>&lt;!\\[CDATA\\[</Begin><End>]]&gt;</End></Span>
    <Span color="DocType" multiline="true"><Begin>&lt;!DOCTYPE</Begin><End>&gt;</End></Span>
    <Span color="XmlDeclaration" multiline="true"><Begin>&lt;\\?</Begin><End>\\?&gt;</End></Span>
    <Span color="XmlTag" multiline="true">
      <Begin>&lt;</Begin>
      <End>&gt;</End>
      <RuleSet>
        <Span color="AttributeValue" multiline="true" ruleSet="EntitySet"><Begin>"</Begin><End>"|(?=&lt;)</End></Span>
        <Span color="AttributeValue" multiline="true" ruleSet="EntitySet"><Begin>'</Begin><End>'|(?=&lt;)</End></Span>
        <Rule color="AttributeName">[\\d\\w_\\-\\.]+(?=(\\s*=))</Rule>
        <Rule color="AttributeValue">=</Rule>
      </RuleSet>
    </Span>
    <Import ruleSet="EntitySet"/>
  </RuleSet>
  <RuleSet name="EntitySet">
    <Rule color="Entity">&amp;[\\w\\d\\#]+;</Rule>
    <Rule color="BrokenEntity">&amp;[\\w\\d\\#]*</Rule>
  </RuleSet>
</SyntaxDefinition>
"""

HTML = """<?xml version="1.0"?>
<SyntaxDefinition name="HTML" XMLNS>
  <Color name="Comment"/>
  <Color name="Digits"/>
  <Color name="ScriptTag"/>
  <Color name="HtmlTag"/>
  <Color name="Tags"/>
  <Color name="Attributes"/>
  <Color name="Slash"/>
  <Color name="Assignment"/>
  <Color name="String"/>
  <Color name="EntityReference"/>
  <RuleSet ignoreCase="true">
    <Span color="Comment" multiline="true"><Begin>&lt;!--</Begin><End>--&gt;</End></Span>
    <Span ruleSet="JavaScriptSet" multiline="true">
      <Begin color="ScriptTag">&lt;script(?:\\s[^&gt;]*)?&gt;</Begin>
      <End color="ScriptTag">&lt;/script\\s*&gt;</End>
    </Span>
    <Span ruleSet="CssSet" multiline="true">
      <Begin color="ScriptTag">&lt;style(?:\\s[^&gt;]*)?&gt;</Begin>
      <End color="ScriptTag">&lt;/style\\s*&gt;</End>
    </Span>
    <Span color="HtmlTag" ruleSet="HtmlTagSet" multiline="true"><Begin>&lt;</Begin><End>&gt;</End></Span>
    <Span color="EntityReference"><Begin>&amp;(?=[\\w\\#]+;)</Begin><End>;</End></Span>
    <Rule color="Digits">\\b0[xX][0-9a-fA-F]+|(\\b\\d+(\\.[0-9]+)?|\\.[0-9]+)([eE][+-]?[0-9]+)?</Rule>
  </RuleSet>
  <RuleSet name="JavaScriptSet">
    <Import ruleSet="JavaScript/"/>
  </RuleSet>
  <RuleSet name="CssSet">
    <Import ruleSet="CSS/"/>
  </RuleSet>
  <RuleSet name="HtmlTagSet" ignoreCase="true">
    <Span color="String"><Begin>"</Begin><End>"</End></Span>
    <Span color="String"><Begin>'</Begin><End>'</End></Span>
    <Rule color="Slash">/</Rule>
    <Rule color="Assignment">=</Rule>
    <Keywords color="Tags">
      <Word>html</Word><Word>head</Word><Word>body</Word><Word>meta</Word><Word>link</Word><Word>script</Word><Word>style</Word>
      <Word>div</Word><Word>span</Word><Word>p</Word><Word>a</Word><Word>img</Word><Word>ul</Word><Word>ol</Word><Word>li</Word>
      <Word>table</Word><Word>tr</Word><Word>td</Word><Word>th</Word><Word>thead</Word><Word>tbody</Word><Word>form</Word>
      <Word>input</Word><Word>button</Word><Word>select</Word><Word>option</Word><Word>textarea</Word><Word>label</Word>
      <Word>h1</Word><Word>h2</Word><Word>h3</Word><Word>h4</Word><Word>h5</Word><Word>h6</Word><Word>br</Word><Word>hr</Word>
      <Word>pre</Word><Word>code</Word><Word>em</Word><Word>strong</Word><Word>b</Word><Word>i</Word><Word>section</Word>
      <Word>header</Word><Word>footer</Word><Word>nav</Word><Word>main</Word><Word>article</Word><Word>aside</Word>
      <Word>iframe</Word><Word>canvas</Word><Word>svg</Word><Word>video</Word><Word>audio</Word><Word>source</Word>
    </Keywords>
    <Keywords color="Attributes">
      <Word>id</Word><Word>class</Word><Word>style</Word><Word>href</Word><Word>src</Word><Word>alt</Word><Word>title</Word>
      <Word>type</Word><Word>name</Word><Word>value</Word><Word>lang</Word><Word>rel</Word><Word>content</Word><Word>charset</Word>
      <Word>width</Word><Word>height</Word><Word>action</Word><Word>method</Word><Word>target</Word><Word>placeholder</Word>
      <Word>disabled</Word><Word>checked</Word><Word>selected</Word><Word>onclick</Word><Word>onload</Word><Word>for</Word>
    </Keywords>
  </RuleSet>
</SyntaxDefinition>
"""

PHP = """<?xml version="1.0"?>
<SyntaxDefinition name="PHP" XMLNS>
  <Color name="Comment"/>
  <Color name="String"/>
  <Color name="NumberLiteral"/>
  <Color name="Punctuation"/>
  <Color name="FunctionCall" fontWeight="bold"/>
  <Color name="ControlStatements" fontWeight="bold"/>
  <Color name="OperatorKeywords" fontWeight="bold"/>
  <Color name="AccessModifiers" fontWeight="bold"/>
  <Color name="ValueTypes" fontWeight="bold"/>
  <RuleSet>
    <Span color="Comment"><Begin>\\#</Begin></Span>
    <Span color="Comment"><Begin>//</Begin></Span>
    <Span color="Comment" multiline="true"><Begin>/\\*</Begin><End>\\*/</End></Span>
    <Rule color="NumberLiteral">\\b0[xX][0-9a-fA-F]+|\\b0[0-9]+|(\\b\\d+(\\.[0-9]+)?|\\.[0-9]+)([eE][+-]?[0-9]+)?</Rule>
    <Rule color="Punctuation">[?,.:;()\\[\\]{}+\\-/%*&lt;&gt;&amp;^!|~@]+</Rule>
    <Rule color="FunctionCall">\\b[\\d\\w_]+(?=\\s*\\()</Rule>
    <Span color="String" multiline="true">
      <Begin>'</Begin><End>'</End>
      <RuleSet><Span begin="\\\\" end="."/></RuleSet>
    </Span>
    <Span color="String" multiline="true">
      <Begin>"</Begin><End>"</End>
      <RuleSet><Span begin="\\\\" end="."/></RuleSet>
    </Span>
    <Span color="String" multiline="true"><Begin>&lt;&lt;&lt;"?[\\d\\w_]+"?$</Begin><End>^\\s*[\\d\\w_]+;?</End></Span>
    <Span color="String" multiline="true"><Begin>&lt;&lt;&lt;'[\\d\\w_]+'$</Begin><End>^\\s*[\\d\\w_]+;?</End></Span>
    <Keywords color="ControlStatements">
      <Word>if</Word><Word>else</Word><Word>elseif</Word><Word>endif</Word><Word>switch</Word><Word>case</Word><Word>default</Word>
      <Word>endswitch</Word><Word>match</Word><Word>for</Word><Word>foreach</Word><Word>endfor</Word><Word>endforeach</Word>
      <Word>while</Word><Word>endwhile</Word><Word>do</Word><Word>break</Word><Word>continue</Word><Word>return</Word>
      <Word>try</Word><Word>catch</Word><Word>finally</Word><Word>throw</Word><Word>goto</Word><Word>yield</Word>
      <Word>include</Word><Word>include_once</Word><Word>require</Word><Word>require_once</Word><Word>echo</Word><Word>print</Word>
      <Word>function</Word><Word>fn</Word><Word>class</Word><Word>interface</Word><Word>trait</Word><Word>enum</Word>
      <Word>extends</Word><Word>implements</Word><Word>namespace</Word><Word>use</Word><Word>new</Word><Word>clone</Word>
      <Word>global</Word><Word>const</Word><Word>declare</Word><Word>isset</Word><Word>unset</Word><Word>empty</Word><Word>list</Word>
    </Keywords>
    <Keywords color="OperatorKeywords">
      <Word>and</Word><Word>or</Word><Word>xor</Word><Word>instanceof</Word><Word>as</Word><Word>insteadof</Word>
      <Word>true</Word><Word>false</Word><Word>null</Word>
    </Keywords>
    <Keywords color="AccessModifiers">
      <Word>public</Word><Word>private</Word><Word>protected</Word><Word>static</Word><Word>abstract</Word><Word>final</Word>
      <Word>readonly</Word><Word>var</Word>
    </Keywords>
    <Keywords color="ValueTypes">
      <Word>int</Word><Word>float</Word><Word>bool</Word><Word>string</Word><Word>array</Word><Word>object</Word><Word>void</Word>
      <Word>mixed</Word><Word>callable</Word><Word>iterable</Word><Word>never</Word>
    </Keywords>
  </RuleSet>
</SyntaxDefinition>
"""

# diff：每一行看第一个字决定颜色；@@ 那一行没有颜色名（C# 版把它当字符串的颜色）
PATCH = """<?xml version="1.0"?>
<SyntaxDefinition name="Patch" XMLNS>
  <Color name="AddedText"/>
  <Color name="RemovedText"/>
  <Color name="UnchangedText"/>
  <Color name="Position"/>
  <Color name="Header"/>
  <Color name="FileName" fontWeight="bold"/>
  <RuleSet>
    <Span color="FileName"><Begin>Index:\\s</Begin></Span>
    <Span color="Header"><Begin>==</Begin></Span>
    <Span color="Header"><Begin>---</Begin></Span>
    <Span color="Header"><Begin>\\+\\+\\+</Begin></Span>
    <Span><Begin>@@</Begin></Span>
    <Span color="RemovedText"><Begin>-</Begin></Span>
    <Span color="AddedText"><Begin>\\+</Begin></Span>
    <Span color="UnchangedText"><Begin>\\s</Begin></Span>
  </RuleSet>
</SyntaxDefinition>
"""

VB = """<?xml version="1.0"?>
<SyntaxDefinition name="VB" XMLNS>
  <Color name="Comment"/>
  <Color name="String"/>
  <Color name="Preprocessor"/>
  <Color name="DataTypes" fontWeight="bold"/>
  <Color name="Keywords" fontWeight="bold"/>
  <Color name="TrueFalse"/>
  <Color name="NumberLiteral"/>
  <RuleSet ignoreCase="true">
    <Span color="Comment"><Begin>'|\\bREM\\b</Begin></Span>
    <Span color="String"><Begin>"</Begin><End>"</End></Span>
    <Span color="Preprocessor"><Begin>^\\s*\\#</Begin></Span>
    <Keywords color="TrueFalse">
      <Word>True</Word><Word>False</Word><Word>Nothing</Word><Word>Me</Word><Word>MyBase</Word>
    </Keywords>
    <Keywords color="DataTypes">
      <Word>Boolean</Word><Word>Byte</Word><Word>Char</Word><Word>Date</Word><Word>Decimal</Word><Word>Double</Word>
      <Word>Integer</Word><Word>Long</Word><Word>Object</Word><Word>Short</Word><Word>Single</Word><Word>String</Word>
      <Word>Variant</Word>
    </Keywords>
    <Keywords color="Keywords">
      <Word>AddHandler</Word><Word>And</Word><Word>AndAlso</Word><Word>As</Word><Word>ByRef</Word><Word>ByVal</Word>
      <Word>Call</Word><Word>Case</Word><Word>Catch</Word><Word>Class</Word><Word>Const</Word><Word>Dim</Word>
      <Word>Do</Word><Word>Each</Word><Word>Else</Word><Word>ElseIf</Word><Word>End</Word><Word>Enum</Word>
      <Word>Exit</Word><Word>Finally</Word><Word>For</Word><Word>Function</Word><Word>Get</Word><Word>GoTo</Word>
      <Word>If</Word><Word>Implements</Word><Word>Imports</Word><Word>In</Word><Word>Inherits</Word><Word>Interface</Word>
      <Word>Is</Word><Word>Loop</Word><Word>Module</Word><Word>Mod</Word><Word>Namespace</Word><Word>New</Word>
      <Word>Next</Word><Word>Not</Word><Word>On</Word><Word>Option</Word><Word>Optional</Word><Word>Or</Word>
      <Word>OrElse</Word><Word>Private</Word><Word>Property</Word><Word>Protected</Word><Word>Public</Word>
      <Word>ReDim</Word><Word>Return</Word><Word>Select</Word><Word>Set</Word><Word>Shared</Word><Word>Static</Word>
      <Word>Step</Word><Word>Structure</Word><Word>Sub</Word><Word>Then</Word><Word>Throw</Word><Word>To</Word>
      <Word>Try</Word><Word>Until</Word><Word>While</Word><Word>With</Word><Word>Xor</Word>
    </Keywords>
    <Rule color="NumberLiteral">\\b[0-9]+(?:\\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|&amp;H[0-9A-Fa-f]+</Rule>
  </RuleSet>
</SyntaxDefinition>
"""

# C# 的 /// 文档注释里的 <标签>（CSharp.xshd 引用 XmlDoc/DocCommentSet 和 XmlDoc/DocComment）
XMLDOC = """<?xml version="1.0"?>
<SyntaxDefinition name="XmlDoc" XMLNS>
  <Color name="XmlString" fontWeight="bold"/>
  <Color name="DocComment"/>
  <Color name="XmlPunctuation" fontWeight="bold"/>
  <Color name="KnownDocTags" fontWeight="bold"/>
  <RuleSet name="DocCommentSet">
    <Span color="DocComment">
      <Begin>&lt;</Begin>
      <End>&gt;</End>
      <RuleSet>
        <Span color="XmlString"><Begin>"</Begin><End>"</End></Span>
        <Keywords color="XmlPunctuation"><Word>/</Word><Word>|</Word><Word>=</Word></Keywords>
        <Keywords color="KnownDocTags">
          <Word>c</Word><Word>code</Word><Word>example</Word><Word>exception</Word><Word>list</Word><Word>para</Word>
          <Word>param</Word><Word>paramref</Word><Word>permission</Word><Word>remarks</Word><Word>returns</Word>
          <Word>see</Word><Word>seealso</Word><Word>summary</Word><Word>value</Word><Word>type</Word><Word>name</Word>
          <Word>cref</Word><Word>item</Word><Word>term</Word><Word>description</Word><Word>listheader</Word>
          <Word>typeparam</Word><Word>typeparamref</Word><Word>inheritdoc</Word>
        </Keywords>
      </RuleSet>
    </Span>
  </RuleSet>
  <RuleSet>
    <Import ruleSet="DocCommentSet"/>
  </RuleSet>
</SyntaxDefinition>
"""

SOURCES = {name: text.replace("XMLNS", _NS) for name, text in
           {"XML": XML, "HTML": HTML, "PHP": PHP, "Patch": PATCH, "VB": VB, "XmlDoc": XMLDOC}.items()}
