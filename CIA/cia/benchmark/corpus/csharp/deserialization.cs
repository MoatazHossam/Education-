// Benchmark corpus — insecure deserialization in C# / .NET (CWE-502).
// VULN lines use a formatter that can instantiate arbitrary types from the payload; SAFE lines use a
// type-constrained deserializer (JSON/XML bound to a known type) that cannot be coerced into a gadget chain.
using System;
using System.IO;
using System.Runtime.Serialization.Formatters.Binary;
using System.Web.Script.Serialization;
using System.Xml.Serialization;
using Newtonsoft.Json;

public class Deser {
    public object VulnBinaryFormatter(HttpRequest Request) {
        var ms = new MemoryStream(Convert.FromBase64String(Request.Form["blob"]));
        return new BinaryFormatter().Deserialize(ms);  // BENCH-VULN: deserialization cwe=CWE-502
    }

    public object VulnObjectStateFormatter(string viewState) {
        return new ObjectStateFormatter().Deserialize(viewState);  // BENCH-VULN: deserialization cwe=CWE-502
    }

    public T VulnTypeNameHandling<T>(string json) {
        var s = new JsonSerializerSettings { TypeNameHandling = TypeNameHandling.All };  // BENCH-VULN: deserialization cwe=CWE-502
        return JsonConvert.DeserializeObject<T>(json, s);
    }

    public Foo SafeJsonConvertTyped(HttpRequest Request) {
        return JsonConvert.DeserializeObject<Foo>(Request.Form["blob"]);  // BENCH-SAFE: deserialization
    }

    public Foo SafeXmlSerializerTyped(Stream input) {
        var ser = new XmlSerializer(typeof(Foo));  // BENCH-SAFE: deserialization
        return (Foo)ser.Deserialize(input);
    }

    public Foo SafeJavaScriptSerializerTyped(string json) {
        return new JavaScriptSerializer().Deserialize<Foo>(json);  // BENCH-SAFE: deserialization
    }
}
