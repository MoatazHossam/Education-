"""Synthetic D365 F&O repository for tests and the sample archive.

All names use the fictional prefix "CIAX"; no Microsoft source code or production metadata is included.
Standard element names (CustTable, SalesFormLetter, LedgerJournalCheckPost, ...) appear only as
*references* (extension targets, relations), exactly as in a real customisation repository.
The repository deliberately contains defects so that every rule family can be tested.
"""

from __future__ import annotations

import zlib
from pathlib import Path
from xml.sax.saxutils import escape

XSI = 'xmlns:i="http://www.w3.org/2001/XMLSchema-instance"'


def _ax_class(name: str, declaration: str, methods: list[tuple[str, str]], root: str = "AxClass") -> str:
    parts = [f'<?xml version="1.0" encoding="utf-8"?>\n<{root} {XSI}>\n\t<Name>{name}</Name>\n\t<SourceCode>\n',
             f"\t\t<Declaration><![CDATA[\n{declaration.strip(chr(10))}\n]]></Declaration>\n\t\t<Methods>\n"]
    for mname, src in methods:
        parts.append(f"\t\t\t<Method>\n\t\t\t\t<Name>{mname}</Name>\n\t\t\t\t<Source><![CDATA[\n{src.strip(chr(10))}\n\n]]></Source>\n\t\t\t</Method>\n")
    parts.append(f"\t\t</Methods>\n\t</SourceCode>\n</{root}>\n")
    return "".join(parts)


def _descriptor(name: str, package: str, refs: list[str], publisher: str = "CIAX Synthetic Ltd", layer: int = 14) -> str:
    r = "".join(f"\t\t<d2p1:string>{x}</d2p1:string>\n" for x in refs)
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<AxModelInfo {XSI}>\n'
            f'\t<AppliedUpdates xmlns:d2p1="http://schemas.microsoft.com/2003/10/Serialization/Arrays" />\n'
            f"\t<Customization>Allow</Customization>\n\t<Description>Synthetic model {name} (CIA test fixture)</Description>\n"
            f"\t<DisplayName>{name} (synthetic)</DisplayName>\n\t<Id>{zlib.crc32(name.encode()) % 900000000 + 100000000}</Id>\n\t<Layer>{layer}</Layer>\n"
            f"\t<Locked>false</Locked>\n\t<ModelModule>{package}</ModelModule>\n"
            f'\t<ModuleReferences xmlns:d2p1="http://schemas.microsoft.com/2003/10/Serialization/Arrays">\n{r}\t</ModuleReferences>\n'
            f"\t<Name>{name}</Name>\n\t<Publisher>{escape(publisher)}</Publisher>\n\t<VersionBuild>0</VersionBuild>\n"
            f"\t<VersionMajor>1</VersionMajor>\n\t<VersionMinor>2</VersionMinor>\n\t<VersionRevision>3</VersionRevision>\n</AxModelInfo>\n")


def _field(name: str, ftype: str, edt: str | None = None, enum: str | None = None) -> str:
    inner = f"\t\t\t<Name>{name}</Name>\n"
    if edt:
        inner += f"\t\t\t<ExtendedDataType>{edt}</ExtendedDataType>\n"
    if enum:
        inner += f"\t\t\t<EnumType>{enum}</EnumType>\n"
    return f'\t\t<AxTableField xmlns="" i:type="AxTableField{ftype}">\n{inner}\t\t</AxTableField>\n'


def _table(name: str, fields: str, *, group: str = "Main", cache: str | None = "None", primary: str | None = None, clustered: str | None = None,
           indexes: str = "", relations: str = "", delete_actions: str = "", table_type: str | None = None, label: str | None = None,
           methods: list[tuple[str, str]] | None = None) -> str:
    src = ""
    if methods is not None:
        src = (f"\t<SourceCode>\n\t\t<Declaration><![CDATA[\npublic class {name} extends common\n{{\n}}\n]]></Declaration>\n\t\t<Methods>\n"
               + "".join(f"\t\t\t<Method>\n\t\t\t\t<Name>{m}</Name>\n\t\t\t\t<Source><![CDATA[\n{s.strip(chr(10))}\n\n]]></Source>\n\t\t\t</Method>\n" for m, s in methods)
               + "\t\t</Methods>\n\t</SourceCode>\n")
    props = f"\t<Label>{label or '@CIAX:' + name}</Label>\n\t<TableGroup>{group}</TableGroup>\n"
    if cache:
        props += f"\t<CacheLookup>{cache}</CacheLookup>\n"
    if clustered:
        props += f"\t<ClusteredIndex>{clustered}</ClusteredIndex>\n"
    if primary:
        props += f"\t<PrimaryIndex>{primary}</PrimaryIndex>\n\t<ReplacementKey>{primary}</ReplacementKey>\n"
    if table_type:
        props += f"\t<TableType>{table_type}</TableType>\n"
    return (f'<?xml version="1.0" encoding="utf-8"?>\n<AxTable {XSI}>\n\t<Name>{name}</Name>\n{src}{props}'
            f"\t<DeleteActions>\n{delete_actions}\t</DeleteActions>\n\t<FieldGroups />\n\t<Fields>\n{fields}\t</Fields>\n"
            f"\t<FullTextIndexes />\n\t<Indexes>\n{indexes}\t</Indexes>\n\t<Mappings />\n\t<Relations>\n{relations}\t</Relations>\n\t<StateMachines />\n</AxTable>\n")


def _index(name: str, fields: list[str], alternate: bool = False) -> str:
    f = "".join(f"\t\t\t\t<AxTableIndexField>\n\t\t\t\t\t<DataField>{x}</DataField>\n\t\t\t\t</AxTableIndexField>\n" for x in fields)
    return (f"\t\t<AxTableIndex>\n\t\t\t<Name>{name}</Name>\n" + ("\t\t\t<AlternateKey>Yes</AlternateKey>\n" if alternate else "")
            + f"\t\t\t<Fields>\n{f}\t\t\t</Fields>\n\t\t</AxTableIndex>\n")


def _relation(name: str, table: str, field: str, related_field: str) -> str:
    return (f'\t\t<AxTableRelation xmlns="" i:type="AxTableRelationForeignKey">\n\t\t\t<Name>{name}</Name>\n\t\t\t<Cardinality>ZeroMore</Cardinality>\n'
            f"\t\t\t<RelatedTable>{table}</RelatedTable>\n\t\t\t<RelatedTableCardinality>ExactlyOne</RelatedTableCardinality>\n"
            f"\t\t\t<RelationshipType>Association</RelationshipType>\n\t\t\t<Constraints>\n"
            f'\t\t\t\t<AxTableRelationConstraint xmlns="" i:type="AxTableRelationConstraintField">\n\t\t\t\t\t<Name>{field}</Name>\n'
            f"\t\t\t\t\t<Field>{field}</Field>\n\t\t\t\t\t<RelatedField>{related_field}</RelatedField>\n\t\t\t\t</AxTableRelationConstraint>\n"
            f"\t\t\t</Constraints>\n\t\t</AxTableRelation>\n")


def _simple(root: str, name: str, body: str, extra_attrs: str = "") -> str:
    return f'<?xml version="1.0" encoding="utf-8"?>\n<{root} {XSI}{extra_attrs}>\n\t<Name>{name}</Name>\n{body}</{root}>\n'


def _entry_point(obj: str, otype: str, grants: dict[str, str]) -> str:
    g = "".join(f"\t\t\t\t<{k}>{v}</{k}>\n" for k, v in grants.items())
    return (f"\t\t<AxSecurityEntryPointReference>\n\t\t\t<Name>{obj}</Name>\n\t\t\t<Grant>\n{g}\t\t\t</Grant>\n"
            f"\t\t\t<ObjectName>{obj}</ObjectName>\n\t\t\t<ObjectType>{otype}</ObjectType>\n\t\t</AxSecurityEntryPointReference>\n")


FULL = {"Create": "Allow", "Delete": "Allow", "Read": "Allow", "Update": "Allow", "Correct": "Allow"}
READ = {"Read": "Allow"}


def write_synthetic_d365_repo(dest: Path) -> Path:
    """Write the synthetic repository under ``dest`` and return ``dest``."""
    dest = Path(dest)
    files: dict[str, str] = {}
    core = "Metadata/CIAXCore"
    m = f"{core}/CIAXCore"
    files[f"{core}/Descriptor/CIAXCore.xml"] = _descriptor("CIAXCore", "CIAXCore", ["ApplicationPlatform", "ApplicationFoundation", "ApplicationSuite",
                                                                                     "CIAXIntegration", "CIAXMissingLib"])
    files["Metadata/CIAXIntegration/Descriptor/CIAXIntegration.xml"] = _descriptor("CIAXIntegration", "CIAXIntegration",
                                                                                   ["ApplicationPlatform", "ApplicationSuite", "CIAXCore"])
    files["Metadata/CIAXReporting/Descriptor/CIAXReporting.xml"] = _descriptor("CIAXReporting", "CIAXReporting", ["ApplicationPlatform", "ApplicationSuite"])

    # ------------------------------------------------------------------ classes
    files[f"{m}/AxClass/CIAXRatingCalculator.xml"] = _ax_class("CIAXRatingCalculator", """
/// <summary>Synthetic batch job that recalculates customer ratings.</summary>
public class CIAXRatingCalculator extends RunBaseBatch
{
    CIAXCustomerRating ratingBuffer;
    #define.CurrentVersion(1)
}
""", [
        ("run", """
    public void run()
    {
        CustTable           custTable;
        CIAXCustomerRating  rating;
        CustTrans           custTrans;
        int                 counter;

        ttsbegin;
        while select custTable
        {
            select firstonly rating
                where rating.AccountNum == custTable.AccountNum;
            if (rating && counter > 0 || counter == 0)
            {
                rating.Rating = CIAXRatingLevel::High;
                rating.doUpdate();
            }
            select sum(AmountMST) from custTrans
                where custTrans.AccountNum == custTable.AccountNum;
            counter++;
        }
        info("Rating calculation finished");
    }"""),
        ("recalc", """
    public void recalc(CIAXCustomerRating _rating)
    {
        try
        {
            ttsbegin;
            _rating.selectForUpdate(true);
            _rating.update();
            ttscommit;
        }
        catch (Exception::UpdateConflict)
        {
            throw Exception::UpdateConflictNotRecovered;
        }
        catch
        {
        }
    }"""),
        ("construct", """
    public static CIAXRatingCalculator construct()
    {
        return new CIAXRatingCalculator();
    }"""),
        ("main", """
    public static void main(Args _args)
    {
        CIAXRatingCalculator calculator = CIAXRatingCalculator::construct();
        if (calculator.prompt())
        {
            calculator.runOperation();
        }
    }"""),
        ("description", """
    public static ClassDescription description()
    {
        return "@CIAX:RatingCalculator";
    }"""),
    ])
    files[f"{m}/AxClass/CIAXSalesFormLetter_Extension.xml"] = _ax_class("CIAXSalesFormLetter_Extension", """
[ExtensionOf(classStr(SalesFormLetter))]
final class CIAXSalesFormLetter_Extension
{
}
""", [
        ("run", """
    public void run()
    {
        next run();
        info("@CIAX:PostedWithRating");
    }"""),
        ("validate", """
    public boolean validate(Object _calledFrom)
    {
        boolean ret = true;
        // Negative example: this wrapper forgets to call next validate()
        return ret;
    }"""),
        ("ciaxRatingNote", """
    public str ciaxRatingNote()
    {
        return "@CIAX:RatingNote";
    }"""),
    ])
    files[f"{m}/AxClass/CIAXCustTable_Extension.xml"] = _ax_class("CIAXCustTable_Extension", """
[ExtensionOf(tableStr(CustTable))]
final class CIAXCustTable_Extension
{
}
""", [
        ("validateWrite", """
    public boolean validateWrite()
    {
        boolean ret = next validateWrite();
        if (ret && !this.CIAXLoyaltyId)
        {
            ret = checkFailed("@CIAX:LoyaltyIdMissing");
        }
        return ret;
    }"""),
    ])
    files[f"{m}/AxClass/CIAXEventHandlers.xml"] = _ax_class("CIAXEventHandlers", """
public static class CIAXEventHandlers
{
}
""", [
        ("CustTable_onInserted", """
    [DataEventHandler(tableStr(CustTable), DataEventType::Inserted)]
    public static void CustTable_onInserted(Common _sender, DataEventArgs _e)
    {
        CustTable custTable = _sender as CustTable;
        CIAXCustomerRating rating;
        rating.AccountNum = custTable.AccountNum;
        rating.insert();
    }"""),
        ("CustTable_onInitialized", """
    [FormEventHandler(formStr(CustTable), FormEventType::Initialized)]
    public static void CustTable_onInitialized(xFormRun _sender, FormEventArgs _e)
    {
    }"""),
        ("LedgerJournalCheckPost_Post_run", """
    [PostHandlerFor(classStr(LedgerJournalCheckPost), methodStr(LedgerJournalCheckPost, run))]
    public static void LedgerJournalCheckPost_Post_run(XppPrePostArgs _args)
    {
        CIAXRatingCalculator::construct();
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingContract.xml"] = _ax_class("CIAXRatingContract", """
[DataContractAttribute]
public class CIAXRatingContract
{
    CIAXRatingLevel minRating;
}
""", [
        ("parmMinRating", """
    [DataMemberAttribute]
    public CIAXRatingLevel parmMinRating(CIAXRatingLevel _minRating = minRating)
    {
        minRating = _minRating;
        return minRating;
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingDP.xml"] = _ax_class("CIAXRatingDP", """
[SRSReportParameterAttribute(classStr(CIAXRatingContract))]
public class CIAXRatingDP extends SrsReportDataProviderBase
{
    CIAXRatingTmp ratingTmp;
}
""", [
        ("getCIAXRatingTmp", """
    [SRSReportDataSetAttribute(tableStr(CIAXRatingTmp))]
    public CIAXRatingTmp getCIAXRatingTmp()
    {
        select ratingTmp;
        return ratingTmp;
    }"""),
        ("processReport", """
    public void processReport()
    {
        CIAXCustomerRating rating;
        while select rating
        {
            ratingTmp.AccountNum = rating.AccountNum;
            ratingTmp.Rating = rating.Rating;
            ratingTmp.insert();
        }
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingReportController.xml"] = _ax_class("CIAXRatingReportController", """
public class CIAXRatingReportController extends SrsReportRunController
{
}
""", [
        ("main", """
    public static void main(Args _args)
    {
        CIAXRatingReportController controller = new CIAXRatingReportController();
        controller.parmReportName(ssrsReportStr(CIAXRatingReport, Report));
        controller.parmArgs(_args);
        controller.startOperation();
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingChangedBusinessEvent.xml"] = _ax_class("CIAXRatingChangedBusinessEvent", """
[BusinessEvents(classStr(CIAXRatingChangedContract), "@CIAX:RatingChanged", "@CIAX:RatingChangedDesc", ModuleAxapta::Customer)]
public final class CIAXRatingChangedBusinessEvent extends BusinessEventsBase
{
    CIAXCustomerRating rating;
}
""", [
        ("buildContract", """
    public BusinessEventsContract buildContract()
    {
        return CIAXRatingChangedContract::newFromRating(rating);
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingExportService.xml"] = _ax_class("CIAXRatingExportService", """
public class CIAXRatingExportService
{
}
""", [
        ("sendRatings", """
    public void sendRatings()
    {
        System.Net.Http.HttpClient client = new System.Net.Http.HttpClient();
        str endpoint = "https://api.ciax-example.invalid/ratings";
        str apiKey;
        CIAXCustomerRating rating;

        apiKey = "ciax-demo-value-not-a-secret";
        while select crosscompany rating
        {
            endpoint = endpoint + rating.AccountNum;
        }
        if (curExt() == "ciax")
        {
            info(strFmt("@CIAX:Sent", endpoint));
        }
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingServiceClass.xml"] = _ax_class("CIAXRatingServiceClass", """
public class CIAXRatingServiceClass
{
}
""", [
        ("getRating", """
    public CIAXRatingLevel getRating(CustAccount _accountNum)
    {
        CIAXCustomerRating rating;
        select firstonly Rating from rating where rating.AccountNum == _accountNum;
        return rating.Rating;
    }"""),
    ])
    files[f"{m}/AxClass/CIAXRatingWorkflowDocument.xml"] = _ax_class("CIAXRatingWorkflowDocument", """
public class CIAXRatingWorkflowDocument extends WorkflowDocument
{
}
""", [("getQueryName", """
    public QueryName getQueryName()
    {
        return queryStr(CIAXRatingQuery);
    }""")])

    # ------------------------------------------------------------------ tables
    files[f"{m}/AxTable/CIAXCustomerRating.xml"] = _table(
        "CIAXCustomerRating",
        _field("AccountNum", "String", edt="CustAccount") + _field("Rating", "Enum", enum="CIAXRatingLevel")
        + _field("LoyaltyId", "String", edt="CIAXLoyaltyId") + _field("RatingDate", "Date", edt="TransDate"),
        group="Main", cache="None", primary="AccountIdx", clustered="AccountIdx",
        indexes=_index("AccountIdx", ["AccountNum"], alternate=True),
        relations=_relation("CustTable", "CustTable", "AccountNum", "AccountNum") + _relation("CIAXLoyalty", "CIAXLoyaltyTable", "LoyaltyId", "LoyaltyId"),
        delete_actions="\t\t<AxTableDeleteAction>\n\t\t\t<Name>CIAXRatingLine</Name>\n\t\t\t<DeleteAction>Cascade</DeleteAction>\n\t\t\t<Table>CIAXRatingLine</Table>\n\t\t</AxTableDeleteAction>\n",
        methods=[("validateWrite", """
    public boolean validateWrite()
    {
        boolean ret = super();
        ttsbegin;
        ttscommit;
        return ret;
    }""")],
    )
    files[f"{m}/AxTable/CIAXRatingLine.xml"] = _table(
        "CIAXRatingLine", _field("AccountNum", "String", edt="CustAccount") + _field("LineNum", "Real", edt="LineNum"),
        group="Transaction", cache=None, label="Rating line")
    files[f"{m}/AxTable/CIAXRatingTmp.xml"] = _table(
        "CIAXRatingTmp", _field("AccountNum", "String", edt="CustAccount") + _field("Rating", "Enum", enum="CIAXRatingLevel"),
        group="Miscellaneous", cache=None, table_type="TempDB")
    files[f"{m}/AxTable/CIAXRatingStaging.xml"] = _table(
        "CIAXRatingStaging", _field("AccountNum", "String", edt="CustAccount"), group="Staging", cache=None,
        primary="StagingIdx", clustered="StagingIdx", indexes=_index("StagingIdx", ["AccountNum"], alternate=True))
    files[f"{m}/AxTable/CIAXLoyaltyTable.xml"] = _table(
        "CIAXLoyaltyTable", _field("LoyaltyId", "String", edt="CIAXLoyaltyId"), group="Group", cache="Found",
        primary="LoyaltyIdx", clustered="LoyaltyIdx", indexes=_index("LoyaltyIdx", ["LoyaltyId"], alternate=True))
    files[f"{m}/AxTableExtension/CustTable.CIAXCore.xml"] = (
        f'<?xml version="1.0" encoding="utf-8"?>\n<AxTableExtension {XSI}>\n\t<Name>CustTable.CIAXCore</Name>\n\t<FieldGroupExtensions />\n'
        f"\t<FieldGroups />\n\t<FieldModifications />\n\t<Fields>\n{_field('CIAXLoyaltyId', 'String', edt='CIAXLoyaltyId')}\t</Fields>\n"
        f"\t<FullTextIndexes />\n\t<Indexes />\n\t<Mappings />\n\t<PropertyModifications />\n\t<RelationExtensions />\n\t<Relations />\n</AxTableExtension>\n")

    # ------------------------------------------------------------------ forms
    files[f"{m}/AxForm/CIAXCustomerRating.xml"] = (
        f'<?xml version="1.0" encoding="utf-8"?>\n<AxForm {XSI} xmlns="Microsoft.Dynamics.AX.Metadata.V6">\n\t<Name>CIAXCustomerRating</Name>\n'
        "\t<SourceCode>\n\t\t<Methods xmlns=\"\">\n\t\t\t<Method>\n\t\t\t\t<Name>classDeclaration</Name>\n\t\t\t\t<Source><![CDATA[\n"
        "[Form]\npublic class CIAXCustomerRating extends FormRun\n{\n}\n]]></Source>\n\t\t\t</Method>\n"
        "\t\t\t<Method>\n\t\t\t\t<Name>init</Name>\n\t\t\t\t<Source><![CDATA[\n    public void init()\n    {\n        super();\n    }\n\n]]></Source>\n\t\t\t</Method>\n"
        "\t\t</Methods>\n\t\t<DataSources xmlns=\"\">\n\t\t\t<DataSource>\n\t\t\t\t<Name>CIAXCustomerRating</Name>\n\t\t\t\t<Methods>\n"
        "\t\t\t\t\t<Method>\n\t\t\t\t\t\t<Name>active</Name>\n\t\t\t\t\t\t<Source><![CDATA[\n        public int active()\n        {\n"
        "            int ret = super();\n            return ret;\n        }\n\n]]></Source>\n\t\t\t\t\t</Method>\n\t\t\t\t</Methods>\n"
        "\t\t\t\t<Fields />\n\t\t\t</DataSource>\n\t\t</DataSources>\n\t\t<DataControls xmlns=\"\" />\n\t\t<Members xmlns=\"\" />\n\t</SourceCode>\n"
        "\t<DataSources>\n\t\t<AxFormDataSource xmlns=\"\">\n\t\t\t<Name>CIAXCustomerRating</Name>\n\t\t\t<Table>CIAXCustomerRating</Table>\n"
        "\t\t\t<Fields />\n\t\t\t<ReferencedDataSources />\n\t\t\t<DataSourceLinks />\n\t\t\t<DerivedDataSources />\n\t\t</AxFormDataSource>\n\t</DataSources>\n"
        "\t<Design>\n\t\t<Caption xmlns=\"\">@CIAX:CustomerRating</Caption>\n\t\t<Pattern xmlns=\"\">SimpleList</Pattern>\n\t\t<Controls xmlns=\"\">\n"
        "\t\t\t<AxFormControl xmlns=\"\" i:type=\"AxFormActionPaneControl\">\n\t\t\t\t<Name>ActionPane</Name>\n\t\t\t\t<Type>ActionPane</Type>\n\t\t\t\t<Controls>\n"
        "\t\t\t\t\t<AxFormControl xmlns=\"\" i:type=\"AxFormMenuFunctionButtonControl\">\n\t\t\t\t\t\t<Name>RecalcButton</Name>\n"
        "\t\t\t\t\t\t<Type>MenuFunctionButton</Type>\n\t\t\t\t\t\t<MenuItemName>CIAXRecalcRating</MenuItemName>\n\t\t\t\t\t\t<MenuItemType>Action</MenuItemType>\n"
        "\t\t\t\t\t</AxFormControl>\n\t\t\t\t</Controls>\n\t\t\t</AxFormControl>\n"
        "\t\t\t<AxFormControl xmlns=\"\" i:type=\"AxFormGridControl\">\n\t\t\t\t<Name>Grid</Name>\n\t\t\t\t<Type>Grid</Type>\n\t\t\t\t<DataSource>CIAXCustomerRating</DataSource>\n"
        "\t\t\t</AxFormControl>\n\t\t</Controls>\n\t</Design>\n\t<Parts />\n</AxForm>\n")
    files[f"{m}/AxFormExtension/CustTable.CIAXCore.xml"] = (
        f'<?xml version="1.0" encoding="utf-8"?>\n<AxFormExtension {XSI}>\n\t<Name>CustTable.CIAXCore</Name>\n\t<ControlModifications />\n'
        "\t<Controls>\n\t\t<AxFormExtensionControl xmlns=\"\">\n\t\t\t<Name>CIAXLoyaltyGroup</Name>\n\t\t\t<FormControl xmlns=\"\" i:type=\"AxFormGroupControl\">\n"
        "\t\t\t\t<Name>CIAXLoyaltyGroup</Name>\n\t\t\t\t<Type>Group</Type>\n\t\t\t</FormControl>\n\t\t\t<Parent>TabGeneral</Parent>\n"
        "\t\t</AxFormExtensionControl>\n\t</Controls>\n\t<DataSourceModifications />\n\t<DataSourceReferences />\n\t<DataSources />\n\t<Parts />\n</AxFormExtension>\n")

    # ------------------------------------------------------------------ entities
    def entity(name: str, public: bool, coll: str | None, dmf: bool, staging: str | None, keys: bool) -> str:
        body = ""
        if dmf:
            body += "\t<DataManagementEnabled>Yes</DataManagementEnabled>\n"
        if staging:
            body += f"\t<DataManagementStagingTable>{staging}</DataManagementStagingTable>\n"
        body += "\t<EntityCategory>Master</EntityCategory>\n"
        if public:
            body += f"\t<IsPublic>Yes</IsPublic>\n\t<PublicCollectionName>{coll}</PublicCollectionName>\n\t<PublicEntityName>{coll[:-1]}</PublicEntityName>\n"
        body += ("\t<Fields>\n\t\t<AxDataEntityViewField xmlns=\"\" i:type=\"AxDataEntityViewMappedField\">\n\t\t\t<Name>AccountNum</Name>\n"
                 "\t\t\t<DataField>AccountNum</DataField>\n\t\t\t<DataSource>CIAXCustomerRating</DataSource>\n\t\t</AxDataEntityViewField>\n\t</Fields>\n")
        if keys:
            body += ("\t<Keys>\n\t\t<AxDataEntityViewKey>\n\t\t\t<Name>EntityKey</Name>\n\t\t\t<Fields>\n\t\t\t\t<AxDataEntityViewKeyField>\n"
                     "\t\t\t\t\t<DataField>AccountNum</DataField>\n\t\t\t\t</AxDataEntityViewKeyField>\n\t\t\t</Fields>\n\t\t</AxDataEntityViewKey>\n\t</Keys>\n")
        body += ("\t<ViewMetadata>\n\t\t<Name>Metadata</Name>\n\t\t<DataSources>\n\t\t\t<AxQuerySimpleRootDataSource>\n\t\t\t\t<Name>CIAXCustomerRating</Name>\n"
                 "\t\t\t\t<DynamicFields>Yes</DynamicFields>\n\t\t\t\t<Table>CIAXCustomerRating</Table>\n\t\t\t\t<DataSources>\n"
                 "\t\t\t\t\t<AxQuerySimpleEmbeddedDataSource>\n\t\t\t\t\t\t<Name>CustTable</Name>\n\t\t\t\t\t\t<Table>CustTable</Table>\n"
                 "\t\t\t\t\t</AxQuerySimpleEmbeddedDataSource>\n\t\t\t\t</DataSources>\n\t\t\t</AxQuerySimpleRootDataSource>\n\t\t</DataSources>\n\t</ViewMetadata>\n")
        return _simple("AxDataEntityView", name, body)

    files[f"{m}/AxDataEntityView/CIAXCustomerRatingEntity.xml"] = entity("CIAXCustomerRatingEntity", True, "CustomerRatings", True, "CIAXRatingStaging", True)
    files[f"{m}/AxDataEntityView/CIAXRatingLineEntity.xml"] = entity("CIAXRatingLineEntity", True, "RatingLines", True, None, False)

    # ------------------------------------------------------------------ EDTs / enums / extensions
    files[f"{m}/AxEdt/CIAXLoyaltyId.xml"] = _simple("AxEdt", "CIAXLoyaltyId", "\t<Label>@CIAX:LoyaltyId</Label>\n\t<Extends>Num</Extends>\n\t<StringSize>20</StringSize>\n",
                                                   ' xmlns="" i:type="AxEdtString"')
    files[f"{m}/AxEdt/CIAXRatingScore.xml"] = _simple("AxEdt", "CIAXRatingScore", "\t<Label>@CIAX:RatingScore</Label>\n\t<Extends>AmountMST</Extends>\n",
                                                     ' xmlns="" i:type="AxEdtReal"')
    files[f"{m}/AxEdtExtension/CustAccount.CIAXCore.xml"] = _simple("AxEdtExtension", "CustAccount.CIAXCore",
                                                                   "\t<PropertyModifications>\n\t\t<AxPropertyModification>\n\t\t\t<Name>Label</Name>\n\t\t\t<Value>@CIAX:Customer</Value>\n\t\t</AxPropertyModification>\n\t</PropertyModifications>\n")
    files[f"{m}/AxEnum/CIAXRatingLevel.xml"] = _simple("AxEnum", "CIAXRatingLevel", "\t<Label>@CIAX:RatingLevel</Label>\n\t<EnumValues>\n"
                                                      + "".join(f"\t\t<AxEnumValue>\n\t\t\t<Name>{v}</Name>\n\t\t\t<Value>{i}</Value>\n\t\t</AxEnumValue>\n" for i, v in enumerate(["Low", "Medium", "High"]))
                                                      + "\t</EnumValues>\n")
    files[f"{m}/AxEnumExtension/SalesStatus.CIAXCore.xml"] = _simple("AxEnumExtension", "SalesStatus.CIAXCore",
                                                                    "\t<EnumValues>\n\t\t<AxEnumValue>\n\t\t\t<Name>CIAXOnHold</Name>\n\t\t\t<Value>50</Value>\n\t\t</AxEnumValue>\n\t</EnumValues>\n")
    files[f"{m}/AxQuery/CIAXRatingQuery.xml"] = _simple("AxQuery", "CIAXRatingQuery",
                                                        "\t<SourceCode>\n\t\t<Methods xmlns=\"\" />\n\t</SourceCode>\n\t<DataSources>\n\t\t<AxQuerySimpleRootDataSource>\n"
                                                        "\t\t\t<Name>CIAXCustomerRating</Name>\n\t\t\t<Table>CIAXCustomerRating</Table>\n\t\t\t<DataSources>\n"
                                                        "\t\t\t\t<AxQuerySimpleEmbeddedDataSource>\n\t\t\t\t\t<Name>CustTable</Name>\n\t\t\t\t\t<Table>CustTable</Table>\n"
                                                        "\t\t\t\t\t<JoinMode>ExistsJoin</JoinMode>\n\t\t\t\t</AxQuerySimpleEmbeddedDataSource>\n\t\t\t</DataSources>\n"
                                                        "\t\t\t<Ranges>\n\t\t\t\t<AxQuerySimpleDataSourceRange>\n\t\t\t\t\t<Name>Rating</Name>\n\t\t\t\t\t<Field>Rating</Field>\n"
                                                        "\t\t\t\t</AxQuerySimpleDataSourceRange>\n\t\t\t</Ranges>\n\t\t</AxQuerySimpleRootDataSource>\n\t</DataSources>\n",
                                                        ' i:type="AxQuerySimple"')

    # ------------------------------------------------------------------ menus / menu items
    files[f"{m}/AxMenuItemDisplay/CIAXCustomerRating.xml"] = _simple("AxMenuItemDisplay", "CIAXCustomerRating", "\t<Label>@CIAX:CustomerRating</Label>\n\t<Object>CIAXCustomerRating</Object>\n")
    files[f"{m}/AxMenuItemDisplay/CIAXUnsecuredRating.xml"] = _simple("AxMenuItemDisplay", "CIAXUnsecuredRating", "\t<Label>Unsecured rating view</Label>\n\t<Object>CIAXCustomerRating</Object>\n")
    files[f"{m}/AxMenuItemAction/CIAXRecalcRating.xml"] = _simple("AxMenuItemAction", "CIAXRecalcRating", "\t<Label>@CIAX:Recalc</Label>\n\t<Object>CIAXRatingCalculator</Object>\n\t<ObjectType>Class</ObjectType>\n")
    files[f"{m}/AxMenuItemOutput/CIAXRatingReport.xml"] = _simple("AxMenuItemOutput", "CIAXRatingReport", "\t<Label>@CIAX:RatingReport</Label>\n\t<Object>CIAXRatingReportController</Object>\n\t<ObjectType>Class</ObjectType>\n")
    files[f"{m}/AxMenu/CIAXRatings.xml"] = _simple("AxMenu", "CIAXRatings", "\t<Label>@CIAX:Ratings</Label>\n\t<Elements>\n"
                                                  "\t\t<AxMenuElement xmlns=\"\" i:type=\"AxMenuElementMenuItem\">\n\t\t\t<Name>CIAXCustomerRating</Name>\n"
                                                  "\t\t\t<MenuItemName>CIAXCustomerRating</MenuItemName>\n\t\t</AxMenuElement>\n\t</Elements>\n")

    # ------------------------------------------------------------------ reports
    def report(name: str) -> str:
        rdl = escape('<?xml version="1.0" encoding="utf-8"?><Report xmlns="http://schemas.microsoft.com/sqlserver/reporting/2016/01/reportdefinition">'
                     '<Body><ReportItems><Textbox Name="Rating"><Value>=Fields!Rating.Value</Value></Textbox></ReportItems></Body></Report>')
        return _simple("AxReport", name,
                       "\t<DataMethods />\n\t<DataSets>\n\t\t<AxReportDataSet xmlns=\"\">\n\t\t\t<Name>CIAXRatingTmp</Name>\n"
                       "\t\t\t<DataSourceType>ReportDataProvider</DataSourceType>\n\t\t\t<Query>SELECT * FROM CIAXRatingDP.CIAXRatingTmp</Query>\n"
                       "\t\t\t<FieldGroups />\n\t\t\t<Fields>\n\t\t\t\t<AxReportDataSetField>\n\t\t\t\t\t<Name>AccountNum</Name>\n\t\t\t\t</AxReportDataSetField>\n"
                       "\t\t\t</Fields>\n\t\t</AxReportDataSet>\n\t</DataSets>\n\t<DefaultParameterGroup>\n\t\t<Name xmlns=\"\">Parameters</Name>\n"
                       "\t\t<ReportParameterBases xmlns=\"\">\n\t\t\t<AxReportParameterBase xmlns=\"\" i:type=\"AxReportParameter\">\n"
                       "\t\t\t\t<Name>CIAXRatingContract_MinRating</Name>\n\t\t\t\t<DataType>System.Int32</DataType>\n\t\t\t</AxReportParameterBase>\n"
                       "\t\t</ReportParameterBases>\n\t</DefaultParameterGroup>\n\t<Designs>\n\t\t<AxReportDesign xmlns=\"\" i:type=\"AxReportPrecisionDesign\">\n"
                       f"\t\t\t<Name>Report</Name>\n\t\t\t<Text>{rdl}</Text>\n\t\t</AxReportDesign>\n\t</Designs>\n")

    files[f"{m}/AxReport/CIAXRatingReport.xml"] = report("CIAXRatingReport")
    files[f"{m}/AxReport/CIAXOrphanReport.xml"] = report("CIAXOrphanReport")

    # ------------------------------------------------------------------ security
    files[f"{m}/AxSecurityPrivilege/CIAXCustomerRatingMaintain.xml"] = _simple(
        "AxSecurityPrivilege", "CIAXCustomerRatingMaintain",
        "\t<Label>@CIAX:MaintainRatings</Label>\n\t<DataEntityPermissions>\n\t\t<AxSecurityDataEntityPermission>\n\t\t\t<Grant>\n\t\t\t\t<Read>Allow</Read>\n"
        "\t\t\t\t<Delete>Allow</Delete>\n\t\t\t</Grant>\n\t\t\t<Name>CIAXCustomerRatingEntity</Name>\n\t\t</AxSecurityDataEntityPermission>\n\t</DataEntityPermissions>\n"
        "\t<DirectAccessPermissions />\n\t<EntryPoints>\n" + _entry_point("CIAXCustomerRating", "MenuItemDisplay", FULL) + "\t</EntryPoints>\n")
    files[f"{m}/AxSecurityPrivilege/CIAXCustomerRatingView.xml"] = _simple(
        "AxSecurityPrivilege", "CIAXCustomerRatingView", "\t<Label>@CIAX:ViewRatings</Label>\n\t<EntryPoints>\n" + _entry_point("CIAXCustomerRating", "MenuItemDisplay", READ) + "\t</EntryPoints>\n")
    files[f"{m}/AxSecurityPrivilege/CIAXRatingPost.xml"] = _simple(
        "AxSecurityPrivilege", "CIAXRatingPost", "\t<Label>@CIAX:PostRatings</Label>\n\t<EntryPoints>\n"
        + _entry_point("CIAXRecalcRating", "MenuItemAction", {"Invoke": "Allow"}) + _entry_point("CIAXRatingReport", "MenuItemOutput", {"Read": "Allow"}) + "\t</EntryPoints>\n")
    files[f"{m}/AxSecurityPrivilege/CIAXUnusedPrivilege.xml"] = _simple(
        "AxSecurityPrivilege", "CIAXUnusedPrivilege", "\t<Label>@CIAX:Unused</Label>\n\t<EntryPoints>\n" + _entry_point("CIAXCustomerRating", "MenuItemDisplay", READ) + "\t</EntryPoints>\n")
    files[f"{m}/AxSecurityDuty/CIAXRatingMaintainDuty.xml"] = _simple(
        "AxSecurityDuty", "CIAXRatingMaintainDuty", "\t<Label>@CIAX:MaintainDuty</Label>\n\t<Privileges>\n\t\t<AxSecurityPrivilegeReference>\n\t\t\t<Name>CIAXCustomerRatingMaintain</Name>\n\t\t</AxSecurityPrivilegeReference>\n\t</Privileges>\n")
    files[f"{m}/AxSecurityDuty/CIAXRatingApproveDuty.xml"] = _simple(
        "AxSecurityDuty", "CIAXRatingApproveDuty", "\t<Label>@CIAX:ApproveDuty</Label>\n\t<Privileges>\n\t\t<AxSecurityPrivilegeReference>\n\t\t\t<Name>CIAXRatingPost</Name>\n\t\t</AxSecurityPrivilegeReference>\n\t</Privileges>\n")
    files[f"{m}/AxSecurityRole/CIAXRatingManager.xml"] = _simple(
        "AxSecurityRole", "CIAXRatingManager",
        "\t<Label>@CIAX:RatingManager</Label>\n\t<Duties>\n\t\t<AxSecurityDutyReference>\n\t\t\t<Name>CIAXRatingMaintainDuty</Name>\n\t\t</AxSecurityDutyReference>\n"
        "\t\t<AxSecurityDutyReference>\n\t\t\t<Name>CIAXRatingApproveDuty</Name>\n\t\t</AxSecurityDutyReference>\n\t</Duties>\n"
        "\t<Privileges>\n\t\t<AxSecurityPrivilegeReference>\n\t\t\t<Name>CIAXCustomerRatingView</Name>\n\t\t</AxSecurityPrivilegeReference>\n\t</Privileges>\n")
    files[f"{m}/AxSecurityRoleExtension/AccountsReceivableClerk.CIAXCore.xml"] = _simple(
        "AxSecurityRoleExtension", "AccountsReceivableClerk.CIAXCore",
        "\t<Duties>\n\t\t<AxSecurityDutyReference>\n\t\t\t<Name>CIAXRatingMaintainDuty</Name>\n\t\t</AxSecurityDutyReference>\n\t</Duties>\n")

    # ------------------------------------------------------------------ workflow / services
    files[f"{m}/AxWorkflowCategory/CIAXRatingCategory.xml"] = _simple("AxWorkflowCategory", "CIAXRatingCategory", "\t<Label>@CIAX:RatingWorkflow</Label>\n\t<Module>Cust</Module>\n")
    files[f"{m}/AxWorkflowTemplate/CIAXRatingApproval.xml"] = _simple(
        "AxWorkflowTemplate", "CIAXRatingApproval", "\t<Label>@CIAX:RatingApproval</Label>\n\t<Category>CIAXRatingCategory</Category>\n"
        "\t<Document>CIAXRatingWorkflowDocument</Document>\n\t<DocumentMenuItem>CIAXCustomerRating</DocumentMenuItem>\n")
    files[f"{m}/AxService/CIAXRatingService.xml"] = _simple(
        "AxService", "CIAXRatingService", "\t<Class>CIAXRatingServiceClass</Class>\n\t<ServiceOperations>\n\t\t<AxServiceOperation>\n"
        "\t\t\t<Name>getRating</Name>\n\t\t\t<MethodName>getRating</MethodName>\n\t\t</AxServiceOperation>\n\t</ServiceOperations>\n")
    files[f"{m}/AxServiceGroup/CIAXRatingServices.xml"] = _simple(
        "AxServiceGroup", "CIAXRatingServices", "\t<AutoDeploy>Yes</AutoDeploy>\n\t<Services>\n\t\t<AxServiceGroupService>\n\t\t\t<Name>CIAXRatingService</Name>\n"
        "\t\t\t<Service>CIAXRatingService</Service>\n\t\t</AxServiceGroupService>\n\t</Services>\n")

    # ------------------------------------------------------------------ labels
    files[f"{m}/AxLabelFile/CIAXLabels_en-US.xml"] = _simple("AxLabelFile", "CIAXLabels_en-US",
                                                            "\t<LabelContentFileName>CIAXLabels.en-US.label.txt</LabelContentFileName>\n\t<LabelFileId>CIAX</LabelFileId>\n\t<Language>en-US</Language>\n")
    files[f"{m}/AxLabelFile/LabelResources/en-US/CIAXLabels.en-US.label.txt"] = (
        "CustomerRating=Customer rating\n ;Synthetic label\nRatingLevel=Rating level\nLoyaltyId=Loyalty ID\nRatingCalculator=Rating calculator\n"
        "PostedWithRating=Posted with rating\nRatingNote=Rating note\nLoyaltyIdMissing=Loyalty ID is missing\n")

    # ------------------------------------------------------------------ integration package
    im = "Metadata/CIAXIntegration/CIAXIntegration"
    files[f"{im}/AxClass/CIAXIntegrationRunner.xml"] = _ax_class("CIAXIntegrationRunner", """
public class CIAXIntegrationRunner extends RunBaseBatch
{
}
""", [("run", """
    public void run()
    {
        CIAXCustomerRating rating;
        CommaStreamIo io = CommaStreamIo::constructForWrite();
        while select AccountNum, Rating from rating
        {
            io.writeExp([rating.AccountNum, rating.Rating]);
        }
    }""")])

    # ------------------------------------------------------------------ reporting package (defects)
    rm = "Metadata/CIAXReporting/CIAXReporting"
    files[f"{rm}/AxClass/CIAXRatingSummary.xml"] = _ax_class("CIAXRatingSummary", """
public class CIAXRatingSummary
{
}
""", [("summarize", """
    public int summarize()
    {
        CIAXCustomerRating rating;
        select count(RecId) from rating;
        return int642int(rating.RecId);
    }""")])
    files[f"{rm}/AxClass/RatingHelperNoPrefix.xml"] = _ax_class("RatingHelperNoPrefix", """
public class RatingHelperNoPrefix
{
}
""", [("help", """
    public void help()
    {
    }""")])
    files[f"{rm}/AxClass/CIAXReportingBase.xml"] = _ax_class("CIAXReportingBase", """
public class CIAXReportingBase
{
}
""", [])
    files[f"{rm}/AxEnum/CIAXRatingLevel.xml"] = files[f"{m}/AxEnum/CIAXRatingLevel.xml"]

    # ------------------------------------------------------------------ VS project
    items = ["AxClass\\CIAXRatingCalculator", "AxClass\\CIAXSalesFormLetter_Extension", "AxTable\\CIAXCustomerRating", "AxForm\\CIAXCustomerRating",
             "AxSecurityRole\\CIAXRatingManager"]
    content = "".join(f'    <Content Include="{x}">\n      <SubType>Content</SubType>\n      <Name>{x.split(chr(92))[-1]}</Name>\n    </Content>\n' for x in items)
    files["Projects/CIAXCoreProject/CIAXCoreProject.rnrproj"] = (
        '<?xml version="1.0" encoding="utf-8"?>\n<Project ToolsVersion="14.0" DefaultTargets="Build" xmlns="http://schemas.microsoft.com/developer/msbuild/2003">\n'
        "  <PropertyGroup>\n    <Configuration Condition=\" '$(Configuration)' == '' \">Debug</Configuration>\n    <Name>CIAXCoreProject</Name>\n"
        "    <Model>CIAXCore</Model>\n    <OutputPath>bin</OutputPath>\n  </PropertyGroup>\n  <ItemGroup>\n" + content + "  </ItemGroup>\n</Project>\n")
    files["README.md"] = "# CIAX synthetic D365 F&O repository\n\nSynthetic Dynamics 365 Finance & Operations customisation used to test CIA. Not real code.\n"

    for rel, text in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return dest
