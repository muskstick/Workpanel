using System.Collections.ObjectModel;
using System.Text;
using System.Text.Encodings.Web;
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Workpanel;

/// <summary>AI 主体之间的上下级关系，以及由此决定的“谁能看谁的会话”。</summary>
public static class Org
{
    static ObservableCollection<Agent> Agents => Store.Config.Agents;

    public static Agent Find(string id) =>
        string.IsNullOrEmpty(id) ? null : Agents.FirstOrDefault(a => a.Id == id);

    public static Agent ByName(string name)
    {
        name = (name ?? "").Trim().Trim('「', '」', '"', '\'');
        return Agents.FirstOrDefault(a => string.Equals(a.Name?.Trim(), name, StringComparison.OrdinalIgnoreCase))
            ?? Agents.FirstOrDefault(a => a.Id == name);
    }

    public static Agent Parent(Agent a) => Find(a?.ParentId);

    public static List<Agent> Children(Agent a) => Agents.Where(x => x.ParentId == a.Id).ToList();

    public static List<Agent> Descendants(Agent a)
    {
        var result = new List<Agent>();
        var queue = new Queue<Agent>(Children(a));
        while (queue.Count > 0 && result.Count <= Agents.Count)
        {
            var next = queue.Dequeue();
            if (result.Contains(next) || next == a) continue;
            result.Add(next);
            foreach (var c in Children(next)) queue.Enqueue(c);
        }
        return result;
    }

    /// <summary>按上下级关系，viewer 能不能看 target 的会话（不含用户的额外授权）。</summary>
    public static bool SeesByRank(Agent viewer, Agent target)
    {
        if (viewer == null || target == null || viewer == target) return false;
        return Store.Config.ViewAllDescendants
            ? Descendants(viewer).Contains(target)
            : target.ParentId == viewer.Id;
    }

    /// <summary>
    /// 会话可见规则：自己的永远可见；下级的可见；其余（上级、同级、别的分支）一律不可见，
    /// 除非用户明确给过授权。
    /// </summary>
    public static bool CanView(Agent viewer, Agent target)
    {
        if (viewer == null || target == null) return false;
        if (viewer == target) return true;
        return SeesByRank(viewer, target) || viewer.ExtraViewIds.Contains(target.Id);
    }

    public static List<Agent> Viewable(Agent viewer) =>
        Agents.Where(a => a != viewer && CanView(viewer, a)).ToList();

    /// <summary>把 parent 设为 child 的上级。会形成“循环领导”时拒绝并返回 false。</summary>
    public static bool SetParent(Agent child, Agent parent)
    {
        if (child == null) return false;
        if (parent == null) { child.ParentId = ""; return true; }
        if (parent == child || Descendants(child).Contains(parent)) return false;
        child.ParentId = parent.Id;
        return true;
    }

    /// <summary>删除一个主体：它的下级改由它的上级接管，别人对它的授权一并清掉。</summary>
    public static void Remove(Agent a)
    {
        foreach (var c in Children(a)) c.ParentId = a.ParentId;
        foreach (var other in Agents) other.ExtraViewIds.Remove(a.Id);
        Agents.Remove(a);
    }

    // 画布上方框的尺寸和排列用的间距：AI 团队画布、自动排列、AI 新建的下级共用这一份
    public const double NodeW = 170, NodeH = 62;
    public const double Margin = 40;
    public const double CanvasW = 2400, CanvasH = 1600;        // 画布最小尺寸，放不下时画布自己撑大
    const double TreeGap = 90;                                 // 互不相干的两棵树之间

    /// <summary>
    /// 把一张画布（scene）上的方框自动排成整齐的树：上级在上、下级在下；每个主体占它整棵下级树的宽度，上级居中在直接下级上方，不会压在一起。
    /// 同一上级下的左右顺序按现在摆的位置（手动调过的左右顺序会保留）；有下级的树并排放在上面，
    /// 光杆的（没上级也没下级）在树的下面按看得见的宽度一行行排开，不会排成一长串跑到右边看不见的地方。
    /// 只排这张画布上的方框；上级不在这张画布上的（项目的总管）当作树根。
    /// viewW / viewH：画布看得见的大小（不知道传 0）。放得下时整体居中；放不下时把间距收紧一些，尽量少滚动。
    /// </summary>
    public static void AutoArrange(Scene scene, double viewW = 0, double viewH = 0)
    {
        var all = scene.Boxes.ToList();
        if (all.Count == 0) return;
        var order = all.Select((a, i) => (a, i)).ToDictionary(x => x.a, x => x.i);
        List<Agent> LeftToRight(IEnumerable<Agent> xs) => xs.OrderBy(scene.X).ThenBy(n => order[n]).ToList();
        Agent Up(Agent n) => scene.ParentIn(n);

        // 1. 整理成森林。每个主体只挂一次；数据里万一有循环（正常不会有），也保证每个都排到
        var kids = new Dictionary<Agent, List<Agent>>();
        var roots = new List<Agent>();
        void Grow(Agent root)
        {
            if (kids.ContainsKey(root)) return;            // 已经挂在别的树上了，不重复排
            roots.Add(root);
            kids[root] = new List<Agent>();
            var queue = new Queue<Agent>();
            queue.Enqueue(root);
            while (queue.Count > 0)
            {
                var cur = queue.Dequeue();
                // 和 Find/Parent 同一个规矩：编号为空的主体不是任何人的上级（否则所有没上级的都会被当成它的下级）
                foreach (var k in LeftToRight(all.Where(n => !string.IsNullOrEmpty(cur.Id) && Up(n) == cur && n != cur && !kids.ContainsKey(n))))
                {
                    kids[k] = new List<Agent>();
                    kids[cur].Add(k);
                    queue.Enqueue(k);
                }
            }
        }
        foreach (var r in LeftToRight(all.Where(n => Up(n) == null))) Grow(r);
        foreach (var n in all)
        {
            if (kids.ContainsKey(n)) continue;
            // 没排到的一定挂在一个圈上（或圈的下面）：先往上走到圈里的一个主体，从它长出来，挂在圈下面的也一起带上
            var c = n;
            var seen = new HashSet<Agent>();
            while (seen.Add(c) && Up(c) is { } p && p != c && !kids.ContainsKey(p)) c = p;
            Grow(c);
        }
        var trees = roots.Where(r => kids[r].Count > 0).ToList();
        var loose = roots.Where(r => kids[r].Count == 0).ToList();

        int Depth(Agent n) => kids[n].Count == 0 ? 1 : 1 + kids[n].Max(Depth);
        var levels = trees.Count == 0 ? 0 : trees.Max(Depth);

        // 2. 间距：看得见的区域放得下就宽松些，放不下就收紧（最紧也不会压在一起）
        double Width(Agent n, double gap) => kids[n].Count == 0 ? NodeW
            : Math.Max(NodeW, kids[n].Sum(k => Width(k, gap)) + gap * (kids[n].Count - 1));
        double TreesWidth(double gap, double between) =>
            trees.Count == 0 ? 0 : trees.Sum(r => Width(r, gap)) + between * (trees.Count - 1);
        double gapX = 40, treeGap = TreeGap;
        foreach (var (gap, between) in new[] { (40.0, TreeGap), (28.0, 60.0), (16.0, 40.0) })
        {
            (gapX, treeGap) = (gap, between);
            if (viewW <= 0 || TreesWidth(gap, between) + 2 * Margin <= viewW) break;
        }
        var treesW = TreesWidth(gapX, treeGap);

        // 光杆的一行放几个：按看得见的宽度；不知道宽度就按树的宽度，至少一行 6 个
        const double looseGap = 30;
        var rowRoom = viewW > 0 ? Math.Max(viewW - 2 * Margin, NodeW)
                                : Math.Max(treesW, 6 * NodeW + 5 * looseGap);
        var perRow = Math.Max(1, (int)((rowRoom + looseGap) / (NodeW + looseGap)));
        if (loose.Count > 0 && trees.Count > 0) perRow = Math.Max(perRow, Math.Min(loose.Count, (int)((treesW + looseGap) / (NodeW + looseGap))));
        var looseRows = (loose.Count + perRow - 1) / perRow;
        var looseW = loose.Count == 0 ? 0 : Math.Min(loose.Count, perRow) * (NodeW + looseGap) - looseGap;

        double stepY = 130;
        var rows = levels + looseRows;
        foreach (var step in new double[] { 130, 110, 92 })
        {
            stepY = step;
            if (viewH <= 0 || Margin + (rows - 1) * step + NodeH + 30 <= viewH) break;
        }

        // 3. 下级在自己那段宽度里从左到右排开；上级居中在第一个和最后一个直接下级之间
        var at = new Dictionary<Agent, (double X, double Y)>();
        void Place(Agent n, double left, int depth)
        {
            var y = Math.Round(Margin + depth * stepY);
            var list = kids[n];
            var w = Width(n, gapX);
            if (list.Count == 0) { at[n] = (Math.Round(left + (w - NodeW) / 2), y); return; }
            var span = list.Sum(k => Width(k, gapX)) + gapX * (list.Count - 1);
            var x = left + (w - span) / 2;
            foreach (var k in list) { Place(k, x, depth + 1); x += Width(k, gapX) + gapX; }
            at[n] = (Math.Round((at[list[0]].X + at[list[^1]].X) / 2), y);
        }
        var blockW = Math.Max(treesW, looseW);
        var left = viewW > 0 && blockW + 2 * Margin < viewW ? Math.Round((viewW - blockW) / 2) : Margin;
        var cursor = left + Math.Round((blockW - treesW) / 2);
        foreach (var r in trees) { Place(r, cursor, 0); cursor += Width(r, gapX) + treeGap; }

        var looseLeft = left + Math.Round((blockW - looseW) / 2);
        for (var i = 0; i < loose.Count; i++)
            at[loose[i]] = (Math.Round(looseLeft + i % perRow * (NodeW + looseGap)), Math.Round(Margin + (levels + i / perRow) * stepY));
        foreach (var (a, p) in at) scene.Move(a, p.X, p.Y);
    }

    /// <summary>在这张画布的 (x, y) 放一个方框会不会压到别的方框（四周至少留 pad）。</summary>
    public static bool IsFree(Scene scene, double x, double y, Agent except = null, double pad = 16) =>
        x >= 0 && y >= 0 && !scene.Boxes.Any(o => o != except &&
            x < scene.X(o) + NodeW + pad && scene.X(o) < x + NodeW + pad &&
            y < scene.Y(o) + NodeH + pad && scene.Y(o) < y + NodeH + pad);

    /// <summary>
    /// 这张画布上离 (wantX, wantY) 最近、不压任何方框的位置。
    /// within：先只在这块区域里找（比如画布上看得见的那一块），从上到下、从左到右；里面没空地了再往外找。
    /// 往外找：先在这一行左右交替找，找不到就往下一行；到了所有方框下面一定是空的，所以一定找得到。
    /// </summary>
    public static (double X, double Y) FreeSpot(Scene scene, double wantX, double wantY, Agent except = null,
                                                (double X, double Y, double W, double H)? within = null)
    {
        if (within is { } box)
        {
            const double fine = 20, dot = 16;                // dot：方框下面连线用的圆点，也要在看得见的区域里
            var right = box.X + Math.Max(box.W, NodeW) - NodeW - 10;
            var lowest = box.Y + Math.Max(box.H, NodeH + dot + 10) - NodeH - dot - 10;
            for (var y = Math.Max(10, Math.Min(wantY, lowest)); y <= lowest; y += fine)
                for (var x = Math.Max(10, box.X + 10); x <= right; x += fine)
                    if (IsFree(scene, x, y, except)) return (Math.Round(x), Math.Round(y));
        }

        const double stepX = NodeW + 30, stepRow = 110;
        var others = scene.Boxes;
        var maxX = Math.Max(CanvasW, others.Count == 0 ? 0 : others.Max(o => scene.X(o) + NodeW)) - NodeW - 10;
        wantX = Math.Clamp(wantX, 10, maxX);
        wantY = Math.Max(10, wantY);
        var bottom = others.Count == 0 ? 0 : others.Max(o => scene.Y(o) + NodeH + 16);    // 留出和 IsFree 一样的间距，到这里一定是空的
        for (var y = wantY; ; y += stepRow)
        {
            for (var i = 0; i < 40; i++)
            {
                var offset = (i + 1) / 2 * (i % 2 == 1 ? 1 : -1);      // 0, +1, -1, +2, -2 ……
                var x = wantX + offset * stepX;
                if (x < 10 || x > maxX) continue;
                if (IsFree(scene, x, y, except)) return (Math.Round(x), Math.Round(y));
            }
            if (y > bottom) return (Math.Round(wantX), Math.Round(y));
        }
    }

    /// <summary>新下级在这张画布上放在哪：上级下面一层；已经有下级就接在最右边那个的右边；被占了就近找空位。</summary>
    public static (double X, double Y) SpotForNewChild(Scene scene, Agent parent, Agent except = null)
    {
        var list = scene.Boxes.Where(k => k != except && scene.ParentIn(k) == parent).ToList();
        var x = list.Count == 0 ? scene.X(parent) : list.Max(scene.X) + NodeW + 40;
        var y = list.Count == 0 ? scene.Y(parent) + 130 : list.Min(scene.Y);
        return FreeSpot(scene, x, y, except);
    }
}
