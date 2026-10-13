// PixelForge native ARM64 compiler/inference pipe, based on official LiteRT APIs.
// Protocol: C name nin nout tflite_bytes input_sizes... output_sizes...\n + model
//           R name\n + raw inputs; F name\n; Q\n
// Responses are ASCII lines; successful R is followed by output byte buffers.
#include "edgetpu_compiler_api.h"
#include "sb_api.h"
// Exact declaration from AOSP libs/binder/ndk/include_platform/android/binder_process.h.
extern "C" void ABinderProcess_startThreadPool(void);
#include <dlfcn.h>
#include <unistd.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

#define API_LIST(X) \
 X(EdgeTpuCompilerCreate) X(EdgeTpuCompilerCompileFlatbuffer) X(EdgeTpuCompilerFreeCompiledCode) X(EdgeTpuCompilerFreeErrorMessage) X(EdgeTpuCompilerDestroy) \
 X(thrInitialize) X(thrContextCreate) X(thrContextDelete) X(thrVendorSetSystemAttributeStr) X(thrLoadSqContainer) X(thrUnloadSqContainer) \
 X(thrGraphCreate) X(thrGraphDelete) X(thrGraphAddSqNode) X(thrGraphAssignSq) X(thrGraphAddEdge) X(thrGraphConnectNodeInput) X(thrGraphConnectNodeOutput) X(thrGraphSetInputEdge) X(thrGraphSetOutputEdge) \
 X(thrInvocationContextGet) X(thrInvocationContextDelete) X(thrRegisterBuffer) X(thrUnregisterBuffer) X(thrInvocationContextAttachBuffer) X(thrInvocationContextDetachBuffer) \
 X(thrInvocationContextPrepareForInvoke) X(thrInvocationContextInvokeOnce) X(thrInvocationContextWait) \
 X(AHardwareBuffer_allocate) X(AHardwareBuffer_release) X(AHardwareBuffer_lock) X(AHardwareBuffer_unlock)
struct Api {
#define FIELD(f) decltype(&f) f##_fn=nullptr;
 API_LIST(FIELD)
#undef FIELD
 bool load(){
  void*lib=dlopen("/vendor/lib64/libedgetpu_litert.so",RTLD_NOW|RTLD_LOCAL|RTLD_NODELETE);
  if(!lib){fprintf(stderr,"dlopen: %s\n",dlerror());return false;}
#define LOAD(f) f##_fn=reinterpret_cast<decltype(&f)>(dlsym(lib,#f));if(!f##_fn){fprintf(stderr,"missing %s\n",#f);return false;}
 API_LIST(LOAD)
#undef LOAD
  return true;
 }
};
Api api;
FILE*protocol=nullptr;
#define printf(...) fprintf(protocol,__VA_ARGS__)
#define puts(text) fprintf(protocol,"%s\n",text)
ThrContext*context=nullptr;
struct Buffer {
 AHardwareBuffer*ahwb=nullptr;
 ThrBufferHandle handle=0;
 bool registered=false,attached=false;
 size_t bytes=0;
 std::string edge;
 Buffer(size_t n,std::string e):bytes(n),edge(std::move(e)){}
 Buffer(const Buffer&)=delete;
 ~Buffer(){release();}
 bool release(){
  bool ok=true;
  if(registered){if(api.thrUnregisterBuffer_fn(context,handle)!=0)ok=false;registered=false;}
  if(ahwb){api.AHardwareBuffer_release_fn(ahwb);ahwb=nullptr;}
  return ok;
 }
 bool make(){
  AHardwareBuffer_Desc d={};d.width=(uint32_t)((bytes+4095)&~(size_t)4095);d.height=1;d.layers=1;d.format=AHARDWAREBUFFER_FORMAT_BLOB;
  d.usage=AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN|AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN;
  if(api.AHardwareBuffer_allocate_fn(&d,&ahwb)!=0)return false;
  registered=api.thrRegisterBuffer_fn(context,kThrBufferTypeAHardwareBuffer,ahwb,0,&handle)==0;
  return registered;
 }
 bool read_input(){
  void*p=nullptr;if(api.AHardwareBuffer_lock_fn(ahwb,AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN,-1,nullptr,&p)!=0)return false;
  size_t read=fread(p,1,bytes,stdin);
  int status=api.AHardwareBuffer_unlock_fn(ahwb,nullptr);
  return read==bytes && status==0;
 }
 bool write_output(){
  void*p=nullptr;if(api.AHardwareBuffer_lock_fn(ahwb,AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN,-1,nullptr,&p)!=0)return false;
  size_t written=fwrite(p,1,bytes,protocol);
  int status=api.AHardwareBuffer_unlock_fn(ahwb,nullptr);
  return written==bytes && status==0;
 }
};
struct Model {
 static size_t next_id;
 std::string prefix,node;
 std::vector<size_t>input_sizes,output_sizes;
 std::vector<char>code;
 ThrSqContainerHandle sq=0;
 bool sq_loaded=false;
 ThrGraph*graph=nullptr;
 ThrInvocationContext*inv=nullptr;
 std::vector<std::unique_ptr<Buffer>>inputs,outputs;
 ~Model(){
  drop_runtime();
 }
 bool compile(std::vector<char>&flatbuffer){
  EdgeTpuCompilerContext*cc=nullptr;
  int status=api.EdgeTpuCompilerCreate_fn(&cc);if(status!=0||!cc){if(cc)api.EdgeTpuCompilerDestroy_fn(cc);return false;}
  char**codes=nullptr;size_t*sizes=nullptr;size_t count=0;char*error=nullptr;const char opts[1]={0};
  status=api.EdgeTpuCompilerCompileFlatbuffer_fn(cc,flatbuffer.data(),flatbuffer.size(),opts,0,&codes,&sizes,&count,&error);
  if(error){fprintf(stderr,"compile error (%d): %s\n",status,error);api.EdgeTpuCompilerFreeErrorMessage_fn(cc,error);}
  bool ok=status==0 && count==1 && codes && codes[0] && sizes && sizes[0];
  if(ok)code.assign(codes[0],codes[0]+sizes[0]);
  if(codes||sizes)api.EdgeTpuCompilerFreeCompiledCode_fn(cc,codes,sizes,count);
  api.EdgeTpuCompilerDestroy_fn(cc);
  return ok;
 }
 bool make(const std::vector<size_t>&ins,const std::vector<size_t>&outs){
  input_sizes=ins;output_sizes=outs;
  return load_runtime(false) && drop_runtime();
 }
 bool load_runtime(bool create_inv=true){
  if(inv)return true;
  prefix="pixel_model_"+std::to_string(++next_id);node=prefix+"_node";
  if(api.thrLoadSqContainer_fn(context,kThrSqContainerTypeMlModel,code.data(),code.size(),&sq)!=0)return false;
  sq_loaded=true;
  graph=api.thrGraphCreate_fn(context);if(!graph)return false;
  if(api.thrGraphAddSqNode_fn(graph,node.c_str(),kThrNodeTypeNpu)!=0 || api.thrGraphAssignSq_fn(graph,node.c_str(),sq,nullptr)!=0)return false;
  for(size_t k=0;k<input_sizes.size();k++){
   inputs.emplace_back(std::make_unique<Buffer>(input_sizes[k],prefix+"_input_"+std::to_string(k)));
   const char*e=inputs.back()->edge.c_str();
   if(api.thrGraphAddEdge_fn(graph,e,kThrEdgeTypeTensor)!=0 || api.thrGraphConnectNodeInput_fn(graph,node.c_str(),e)!=0 || api.thrGraphSetInputEdge_fn(graph,e)!=0)return false;
  }
  for(size_t k=0;k<output_sizes.size();k++){
   outputs.emplace_back(std::make_unique<Buffer>(output_sizes[k],prefix+"_output_"+std::to_string(k)));
   const char*e=outputs.back()->edge.c_str();
   if(api.thrGraphAddEdge_fn(graph,e,kThrEdgeTypeTensor)!=0 || api.thrGraphConnectNodeOutput_fn(graph,node.c_str(),e)!=0 || api.thrGraphSetOutputEdge_fn(graph,e)!=0)return false;
  }
  for(auto&b:inputs)if(!b->make())return false;
  for(auto&b:outputs)if(!b->make())return false;
  return !create_inv || ensure_inv();
 }
 bool ensure_inv(){
  if(inv)return true;
  inv=api.thrInvocationContextGet_fn(graph,context);if(!inv)return false;
  for(auto&b:inputs){if(api.thrInvocationContextAttachBuffer_fn(inv,context,b->edge.c_str(),b->handle)!=0)return false;b->attached=true;}
  for(auto&b:outputs){if(api.thrInvocationContextAttachBuffer_fn(inv,context,b->edge.c_str(),b->handle)!=0)return false;b->attached=true;}
  return true;
 }
 bool drop_inv(){
  if(!inv)return true;
  bool ok=true;
  for(auto&b:inputs)if(b->attached){if(api.thrInvocationContextDetachBuffer_fn(inv,context,b->edge.c_str(),b->handle)!=0)ok=false;b->attached=false;}
  for(auto&b:outputs)if(b->attached){if(api.thrInvocationContextDetachBuffer_fn(inv,context,b->edge.c_str(),b->handle)!=0)ok=false;b->attached=false;}
  if(api.thrInvocationContextDelete_fn(graph,inv)!=0)ok=false;
  inv=nullptr;return ok;
 }
 bool drop_runtime(){
  bool ok=drop_inv();
  for(auto&b:inputs)if(!b->release())ok=false;
  for(auto&b:outputs)if(!b->release())ok=false;
  if(graph){if(api.thrGraphDelete_fn(graph)!=0)ok=false;graph=nullptr;}
  // Keep edge-name strings alive through graph deletion; the vendor may retain them.
  inputs.clear();outputs.clear();
  if(sq_loaded){if(api.thrUnloadSqContainer_fn(context,sq)!=0)ok=false;sq_loaded=false;sq=0;}
  return ok;
 }
 bool invoke(){return ensure_inv() && api.thrInvocationContextPrepareForInvoke_fn(inv,false)==0 && api.thrInvocationContextInvokeOnce_fn(inv)==0 && api.thrInvocationContextWait_fn(inv)==0;}
};
size_t Model::next_id=0;
int main(){
 int output_fd=dup(STDOUT_FILENO);if(output_fd<0)return 3;
 if(dup2(STDERR_FILENO,STDOUT_FILENO)<0)return 3;
 protocol=fdopen(output_fd,"wb");if(!protocol)return 3;
 setvbuf(protocol,nullptr,_IONBF,0);
 if(!api.load())return 3;
 auto start_pool=reinterpret_cast<decltype(&ABinderProcess_startThreadPool)>(dlsym(RTLD_DEFAULT,"ABinderProcess_startThreadPool"));
 if(start_pool)start_pool();
 if(api.thrInitialize_fn()!=0)return 3;
 context=api.thrContextCreate_fn();if(!context)return 3;
 if(api.thrVendorSetSystemAttributeStr_fn(context,"edgetpu_use_tpu_tachyon","1")!=0 || api.thrVendorSetSystemAttributeStr_fn(context,"sq_container_load_method","dmabuf")!=0)return 3;
 printf("READY PIXELFORGE_NPU_PIPE 1\n");
 std::map<std::string,std::unique_ptr<Model>>models;
 int exit_status=0;
 char line[65536];
 while(fgets(line,sizeof(line),stdin)){
  if(!strchr(line,'\n')){puts("ERR HEADER_SIZE");exit_status=2;break;}
  std::istringstream s(line);char op=0;s>>op;
  if(op=='Q'){puts("OK QUIT");break;}
  std::string name;s>>name;if(name.empty()||name.size()>128){puts("ERR NAME");exit_status=2;break;}
  if(op=='F'){models.erase(name);puts("OK FREED");continue;}
  if(op=='I'){auto it=models.find(name);if(it==models.end())puts("ERR UNKNOWN_MODEL");else printf("OK INFO %zu %d\n",it->second->code.size(),it->second->inv?1:0);continue;}
  if(op=='C'){
   size_t ni=0,no=0,n=0;s>>ni>>no>>n;
   if(!s || ni==0||ni>512||no==0||no>512||n==0||n>(size_t)2*1024*1024*1024){puts("ERR COMPILE_HEADER");exit_status=2;break;}
   std::vector<size_t>ins(ni),outs(no);bool valid=true;
   for(auto&v:ins){s>>v;if(!s||v==0||v>1024*1024*1024)valid=false;}
   for(auto&v:outs){s>>v;if(!s||v==0||v>1024*1024*1024)valid=false;}
   if(!valid){puts("ERR BUFFER_HEADER");exit_status=2;break;}
   std::vector<char>flatbuffer(n);if(fread(flatbuffer.data(),1,n,stdin)!=n){puts("ERR MODEL_INPUT");exit_status=2;break;}
   models.erase(name);
   auto m=std::make_unique<Model>();
   if(!m->compile(flatbuffer)){puts("ERR COMPILE");continue;}
   flatbuffer.clear();flatbuffer.shrink_to_fit();
   if(!m->make(ins,outs)){puts("ERR MODEL_LOAD");continue;}
   size_t bytes=m->code.size();
   models[name]=std::move(m);printf("OK COMPILED %s %zu\n",name.c_str(),bytes);
  }else if(op=='R'){
   auto it=models.find(name);if(it==models.end()){puts("ERR UNKNOWN_MODEL");exit_status=2;break;}
   Model&m=*it->second;if(!m.load_runtime()){puts("ERR MODEL_RELOAD");exit_status=2;break;}
   bool ok=true;for(auto&b:m.inputs)if(!b->read_input()){ok=false;break;}
   if(!ok){puts("ERR TENSOR_INPUT");exit_status=2;break;}
   if(!m.invoke()){puts("ERR INVOKE");exit_status=2;break;}
   size_t total=0;for(auto&b:m.outputs)total+=b->bytes;printf("OK OUTPUT %zu %zu\n",m.outputs.size(),total);
   for(auto&b:m.outputs)if(!b->write_output())ok=false;
   if(!m.drop_runtime())ok=false;
   if(!ok){exit_status=2;break;}
  }else {puts("ERR COMMAND");exit_status=2;break;}
 }
 if(ferror(stdin))exit_status=2;
 models.clear();api.thrContextDelete_fn(context);return exit_status;
}
