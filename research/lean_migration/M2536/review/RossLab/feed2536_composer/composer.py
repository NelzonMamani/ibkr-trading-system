"""Scoped off-line Composer repairs; no actual assembly loading or MEF runtime."""
from third_party.lean.structured import runtime as rt
class TypedExportList(rt.Seq):
    def __init__(self,interface):super().__init__();self.interface=interface
    def Add(self,instance):
        if not isinstance(instance,self.interface):raise TypeError('Export must implement interface')
        super().Add(instance)

def cs_8cce60ba5600_11_GetExportedValueByTypeName(ctx, typeName, forceTypeNameOnExisting=rt.MISSING):
    if forceTypeNameOnExisting is rt.MISSING:
        forceTypeNameOnExisting = True
    try:
        instance = ctx.GetParts[rt.typeof(ctx, 'T')]().FirstOrDefault(lambda x: not forceTypeNameOnExisting or x.GetType().MatchesTypeName(typeName))
        if instance != None:
            return instance
        type = rt.typeof(ctx, 'T')

        def _cs1(type1):
            try:
                return type.IsAssignableFrom(type1) and type1.MatchesTypeName(typeName)
            except Exception:
                return False
        typeT = ctx._exportedTypes.Where(_cs1).FirstOrDefault()
        if typeT != None:
            instance = rt.cast(ctx, 'T', ctx.Activator.CreateInstance(typeT))
        if instance == None:

            def _cs2(x):
                try:
                    xType = ctx.ReflectionModelServices.GetPartType(x).Value
                    return type.IsAssignableFrom(xType) and xType.MatchesTypeName(typeName)
                except Exception:
                    return False
            selectedPart = ctx._composableParts.Where(_cs2).FirstOrDefault()
            if selectedPart == None:
                raise rt.construct(ctx, 'ArgumentException', 'Unable to locate any exports matching the requested typeName: ' + rt.render(typeName, '') + '. Type: ' + rt.render(type, ''), 'typeName')
            exportDefinition = selectedPart.ExportDefinitions.First(lambda x: x.ContractName == ctx.AttributedModelServices.GetContractName(type))
            instance = rt.cast(ctx, 'T', selectedPart.CreatePart().GetExportedValue(exportDefinition))
        exportedParts = instance.GetType().GetInterfaces().Where(lambda interfaceType: interfaceType.GetCustomAttribute[rt.typeof(ctx, 'InheritedExportAttribute')]() != None)
        with ctx._exportedValuesLockObject:
            for export in exportedParts:
                exportList = ctx._exportedValues.get(export)
                if exportList == None:
                    list = TypedExportList(export)
                    list.Add(instance)
                    ctx._exportedValues[export] = list
                else:
                    rt.cast(ctx, 'IList', exportList).Add(instance)
            return instance
    except rt.typeof(ctx, 'ReflectionTypeLoadException') as err:
        for exception in err.LoaderExceptions:
            ctx.Log.Error(exception)
            ctx.Log.Error(exception.ToString())
        if err.InnerException != None:
            ctx.Log.Error(err.InnerException)
        raise

def cs_8cce60ba5600_14_LoadPartsSafely(ctx, files):
    try:
        exportedTypes = rt.construct(ctx, 'ConcurrentBag<Type>')
        catalogs = rt.construct(ctx, 'ConcurrentBag<ComposablePartCatalog>')

        def _cs1(file):
            try:
                try:
                    asmName = ctx.AssemblyName.GetAssemblyName(file)
                    assembly = ctx.Assembly.Load(asmName)
                except Exception:
                    assembly = ctx.Assembly.LoadFrom(file)
                if str(ctx.Path.GetFileName(file)).startswith('QuantConnect.'):
                    for type in assembly.ExportedTypes.Where(lambda type: (not type.IsAbstract and (not type.IsInterface)) and (not type.IsEnum)):
                        exportedTypes.Add(type)
                asmCatalog = rt.construct(ctx, 'AssemblyCatalog', assembly)
                parts = asmCatalog.Parts.ToArray()
                if len(parts) > 0:
                    catalogs.Add(asmCatalog)
            except rt.typeof(ctx, 'Exception') as ex:
                if 'quickfix.fix' not in str(file).lower():
                    ctx.Log.Trace('Composer.LoadPartsSafely(' + rt.render(file, '') + '): Skipping ' + rt.render(ex.GetType().Name, '') + ': ' + rt.render(ex.Message, ''))
        ctx.Parallel.ForEach(files, _cs1)
        ctx._exportedTypes = rt.construct(ctx, 'List<Type>', exportedTypes)
        aggregate = rt.construct(ctx, 'AggregateCatalog', catalogs)
        ctx._compositionContainer = rt.construct(ctx, 'CompositionContainer', aggregate)
        ctx._composableParts = ctx._compositionContainer.Catalog.Parts.ToList()
    except rt.typeof(ctx, 'Exception') as exception:
        if not isinstance(exception, rt.typeof(ctx, 'ThreadAbortException')):
            ctx.Log.Error(exception)
