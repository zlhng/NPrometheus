// Roslyn parser: turns a C# repo into symbol-level chunks plus a call/reference graph.
//
// POST /analyze { "root": "/data/repos/OneDispenser" }
//   -> { symbols: [...], edges: [...], files: [...] }
//
// The repo is compiled in-memory from its .cs files (no MSBuild, no NuGet restore),
// so calls between symbols defined in the repo resolve; calls into external
// packages are simply not added to the graph.
using System.Text;
using Microsoft.CodeAnalysis;
using Microsoft.CodeAnalysis.CSharp;
using Microsoft.CodeAnalysis.CSharp.Syntax;

var builder = WebApplication.CreateBuilder(args);
var app = builder.Build();

app.MapGet("/health", () => "ok");
app.MapPost("/analyze", (AnalyzeRequest req) =>
{
    if (string.IsNullOrWhiteSpace(req.Root) || !Directory.Exists(req.Root))
        return Results.BadRequest(new { error = $"root not found: {req.Root}" });
    return Results.Ok(Analyzer.Analyze(req.Root));
});

app.Run();

record AnalyzeRequest(string Root);
record Sym(string Id, string Name, string Kind, string File, int StartLine, int EndLine, string Container, string Text);
record Edge(string From, string To, string Kind);
record AnalyzeResult(List<Sym> Symbols, List<Edge> Edges, List<string> Files);

static class Analyzer
{
    static readonly string[] SkipDirs = { "bin", "obj", ".git", ".vs", "node_modules", "packages" };

    static readonly SymbolDisplayFormat IdFormat = SymbolDisplayFormat.CSharpErrorMessageFormat;

    public static AnalyzeResult Analyze(string root)
    {
        var files = Directory.EnumerateFiles(root, "*.cs", SearchOption.AllDirectories)
            .Where(f => !IsSkipped(root, f))
            .ToList();

        var trees = new List<SyntaxTree>();
        foreach (var f in files)
        {
            try { trees.Add(CSharpSyntaxTree.ParseText(File.ReadAllText(f), path: f)); }
            catch (IOException) { /* file vanished or locked mid-scan */ }
        }

        var tpa = (AppContext.GetData("TRUSTED_PLATFORM_ASSEMBLIES") as string ?? "")
            .Split(Path.PathSeparator, StringSplitOptions.RemoveEmptyEntries)
            .Select(p => (MetadataReference)MetadataReference.CreateFromFile(p));

        var compilation = CSharpCompilation.Create(
            "analysis", trees, tpa,
            new CSharpCompilationOptions(OutputKind.DynamicallyLinkedLibrary));

        var symbols = new List<Sym>();
        var edges = new HashSet<Edge>();

        foreach (var tree in trees)
        {
            var model = compilation.GetSemanticModel(tree, ignoreAccessibility: true);
            var rel = Path.GetRelativePath(root, tree.FilePath).Replace('\\', '/');
            var rootNode = tree.GetRoot();

            foreach (var node in rootNode.DescendantNodes())
            {
                switch (node)
                {
                    case BaseTypeDeclarationSyntax type:
                        AddSymbol(model, type, rel, KindOf(type), TypeSkeleton(type), symbols);
                        AddBaseEdges(model, type, edges);
                        break;
                    case DelegateDeclarationSyntax del:
                        AddSymbol(model, del, rel, "Delegate", del.ToString(), symbols);
                        break;
                    case MethodDeclarationSyntax m:
                        AddSymbol(model, m, rel, "Method", WithDocs(m), symbols);
                        break;
                    case ConstructorDeclarationSyntax c:
                        AddSymbol(model, c, rel, "Constructor", WithDocs(c), symbols);
                        break;
                    case PropertyDeclarationSyntax p when HasLogic(p):
                        // Only properties with real logic get their own chunk;
                        // auto-properties live in the type skeleton.
                        AddSymbol(model, p, rel, "Property", WithDocs(p), symbols);
                        break;
                }
            }

            CollectEdges(model, rootNode, edges);
        }

        return new AnalyzeResult(
            symbols,
            edges.ToList(),
            trees.Select(t => Path.GetRelativePath(root, t.FilePath).Replace('\\', '/')).ToList());
    }

    static bool IsSkipped(string root, string file)
    {
        var parts = Path.GetRelativePath(root, file).Split(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
        if (parts.Take(parts.Length - 1).Any(p => SkipDirs.Contains(p, StringComparer.OrdinalIgnoreCase))) return true;
        var name = parts[^1];
        return name.EndsWith(".g.cs", StringComparison.OrdinalIgnoreCase)
            || name.EndsWith(".g.i.cs", StringComparison.OrdinalIgnoreCase)
            || name.EndsWith(".Designer.cs", StringComparison.OrdinalIgnoreCase)
            || name.Equals("AssemblyInfo.cs", StringComparison.OrdinalIgnoreCase);
    }

    static bool HasLogic(PropertyDeclarationSyntax p) =>
        p.ExpressionBody != null ||
        (p.AccessorList != null && p.AccessorList.Accessors.Any(a => a.Body != null || a.ExpressionBody != null));

    static string KindOf(BaseTypeDeclarationSyntax t) => t switch
    {
        InterfaceDeclarationSyntax => "Interface",
        StructDeclarationSyntax => "Struct",
        EnumDeclarationSyntax => "Enum",
        RecordDeclarationSyntax => "Record",
        _ => "Class",
    };

    static string Id(ISymbol s) => s.OriginalDefinition.ToDisplayString(IdFormat);

    static void AddSymbol(SemanticModel model, SyntaxNode node, string file, string kind, string text, List<Sym> output)
    {
        var sym = model.GetDeclaredSymbol(node);
        if (sym == null) return;
        var span = node.GetLocation().GetLineSpan();
        var container = sym.ContainingType != null
            ? sym.ContainingType.ToDisplayString(IdFormat)
            : sym.ContainingNamespace?.ToDisplayString() ?? "";
        output.Add(new Sym(Id(sym), sym.Name, kind, file,
            span.StartLinePosition.Line + 1, span.EndLinePosition.Line + 1, container, text));
    }

    /// Declaration text including its doc comment, without surrounding blank lines.
    static string WithDocs(SyntaxNode node) => node.ToFullString().Trim('\r', '\n');

    /// A type is chunked as a skeleton: its header plus one line per member.
    /// Method bodies are separate chunks, so the skeleton stays small and
    /// answers "what does this class contain" on its own.
    static string TypeSkeleton(BaseTypeDeclarationSyntax type)
    {
        if (type is not TypeDeclarationSyntax t) return WithDocs(type); // enums: keep whole

        var sb = new StringBuilder();
        var docs = t.GetLeadingTrivia().ToFullString().Trim();
        if (docs.Length > 0) sb.AppendLine(docs);
        sb.Append(t.Modifiers.ToString()).Append(' ')
          .Append(t.Keyword.Text).Append(' ')
          .Append(t.Identifier.Text);
        if (t.TypeParameterList != null) sb.Append(t.TypeParameterList.ToString());
        if (t.BaseList != null) sb.Append(' ').Append(t.BaseList.ToString());
        sb.AppendLine().AppendLine("{");

        foreach (var member in t.Members)
        {
            string? line = member switch
            {
                MethodDeclarationSyntax m => $"{m.Modifiers} {m.ReturnType} {m.Identifier}{m.TypeParameterList}{m.ParameterList};",
                ConstructorDeclarationSyntax c => $"{c.Modifiers} {c.Identifier}{c.ParameterList};",
                PropertyDeclarationSyntax p => $"{p.Modifiers} {p.Type} {p.Identifier} {{ ... }}",
                FieldDeclarationSyntax f => $"{f.Modifiers} {f.Declaration};",
                EventFieldDeclarationSyntax e => $"{e.Modifiers} event {e.Declaration};",
                BaseTypeDeclarationSyntax nested => $"{nested.Modifiers} (nested type) {nested.Identifier};",
                _ => null,
            };
            if (line != null) sb.Append("    ").AppendLine(line.Trim());
        }
        sb.Append('}');
        return sb.ToString();
    }

    static void AddBaseEdges(SemanticModel model, BaseTypeDeclarationSyntax type, HashSet<Edge> edges)
    {
        if (model.GetDeclaredSymbol(type) is not INamedTypeSymbol sym) return;
        var bases = new List<INamedTypeSymbol>(sym.Interfaces);
        if (sym.BaseType != null) bases.Add(sym.BaseType);
        foreach (var b in bases.Where(InSource))
            edges.Add(new Edge(Id(sym), Id(b), "inherits"));
    }

    static void CollectEdges(SemanticModel model, SyntaxNode root, HashSet<Edge> edges)
    {
        foreach (var node in root.DescendantNodes())
        {
            ISymbol? target;
            string kind;

            if (node is InvocationExpressionSyntax || node is BaseObjectCreationExpressionSyntax)
            {
                target = Resolve(model, node);
                kind = "calls";
            }
            else if (node is IdentifierNameSyntax)
            {
                // The callee name of an invocation is already covered above.
                var top = node.Parent is MemberAccessExpressionSyntax ma && ma.Name == node ? ma : node;
                if (top.Parent is InvocationExpressionSyntax inv && inv.Expression == top) continue;
                target = Resolve(model, node);
                if (target is not (INamedTypeSymbol or IPropertySymbol or IFieldSymbol or IEventSymbol or IMethodSymbol)) continue;
                kind = "references";
            }
            else continue;

            if (target == null || !InSource(target)) continue;
            if (target is IMethodSymbol { ReducedFrom: { } reduced }) target = reduced;

            var owner = EnclosingSymbol(model, node);
            if (owner == null) continue;
            var from = Id(owner);
            var to = Id(target);
            if (from != to) edges.Add(new Edge(from, to, kind));
        }
    }

    static ISymbol? Resolve(SemanticModel model, SyntaxNode node)
    {
        var info = model.GetSymbolInfo(node);
        return info.Symbol ?? info.CandidateSymbols.FirstOrDefault();
    }

    static bool InSource(ISymbol s) => s.Locations.Any(l => l.IsInSource);

    static ISymbol? EnclosingSymbol(SemanticModel model, SyntaxNode node)
    {
        foreach (var a in node.Ancestors())
        {
            if (a is BaseMethodDeclarationSyntax or BasePropertyDeclarationSyntax or BaseTypeDeclarationSyntax)
                return model.GetDeclaredSymbol(a);
        }
        return null;
    }
}
