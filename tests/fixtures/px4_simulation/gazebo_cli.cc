// Personal simulation CLI adapter over the installed Harmonic Transport API.
// No host connections, arming, download, or generic service proxy.
#include <gz/transport/Node.hh>
#include <gz/transport/Publisher.hh>
#include <gz/msgs/empty.pb.h>
#include <gz/msgs/stringmsg_v.pb.h>
#include <gz/msgs/entity_factory.pb.h>
#include <gz/msgs/boolean.pb.h>
#include <google/protobuf/text_format.h>
#include <iostream>
#include <string>
#include <vector>
#include <unistd.h>

int main(int argc, char **argv) {
  if (argc >= 2 && std::string(argv[1]) == "sim") {
    argv[0] = const_cast<char *>("/usr/bin/gz");
    execv(argv[0], argv);
    return 126;
  }
  if (argc == 3 && std::string(argv[1]) == "topic" && std::string(argv[2]) == "-l") {
    gz::transport::Node node;
    std::vector<std::string> topics;
    node.TopicList(topics);
    for (const auto &topic : topics) std::cout << topic << '\n';
    return 0;
  }
  if (argc < 3 || std::string(argv[1]) != "service") return 64;
  std::string service, reqtype, reptype, request;
  unsigned int timeout = 1000;
  bool info = false;
  for (int i=2; i<argc; ++i) {
    std::string arg = argv[i];
    if (arg == "-i") { info = true; continue; }
    if (i+1 == argc) return 64;
    std::string value = argv[++i];
    if (arg == "-s" || arg == "--service") service = value;
    else if (arg == "--reqtype") reqtype = value;
    else if (arg == "--reptype") reptype = value;
    else if (arg == "--req") request = value;
    else if (arg == "--timeout" && (value == "1000" || value == "5000")) timeout = std::stoul(value);
    else return 64;
  }
  gz::transport::Node node;
  if (info && service == "/world/default/scene/info") {
    std::vector<std::string> services;
    node.ServiceList(services);
    std::vector<gz::transport::ServicePublisher> providers;
    if (!node.ServiceInfo(service, providers) || providers.empty()) return 2;
    std::cout << "Service providers: " << providers.size() << '\n';
    return 0;
  }
  bool result = false;
  if (service == "/gazebo/worlds" && reqtype == "gz.msgs.Empty" && reptype == "gz.msgs.StringMsg_V" && request.empty()) {
    gz::msgs::Empty req;
    gz::msgs::StringMsg_V rep;
    if (!node.Request(service, req, timeout, rep, result) || !result) return 2;
    std::cout << rep.DebugString();
    return 0;
  }
  if (service == "/world/default/create" && reqtype == "gz.msgs.EntityFactory" && reptype == "gz.msgs.Boolean") {
    gz::msgs::EntityFactory req;
    gz::msgs::Boolean rep;
    if (!google::protobuf::TextFormat::ParseFromString(request, &req)) return 65;
    if (req.name() != "x500_0" || req.allow_renaming() || req.sdf().find("file:///opt/aah-runtime/models/x500/model.sdf") == std::string::npos) return 66;
    if (!node.Request(service, req, timeout, rep, result) || !result || !rep.data()) return 2;
    std::cout << rep.DebugString();
    return 0;
  }
  return 64;
}
