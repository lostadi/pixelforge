#define _GNU_SOURCE
#include <sched.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#define S(v) v=v*1664525u+(v>>15)
static volatile unsigned sink;
static double ms(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec*1e3+t.tv_nsec/1e6;}
__attribute__((noinline)) static unsigned chain(long n){unsigned x=1;for(long i=0;i<n;i++)S(x);return x;}
__attribute__((noinline)) static unsigned ilp(long n){
  unsigned a=1,b=2,c=3,d=4,e=5,f=6,g=7,h=8;
  for(long i=0;i<n;i++){S(a);S(b);S(c);S(d);S(e);S(f);S(g);S(h);}
  return a^b^c^d^e^f^g^h;
}
static long khz(int c){char p[96];sprintf(p,"/sys/devices/system/cpu/cpu%d/cpufreq/scaling_cur_freq",c);
  FILE*f=fopen(p,"r");long k=0;if(f){if(fscanf(f,"%ld",&k)!=1)k=0;fclose(f);}return k;}
int main(int argc,char**argv){
  int cpu=argc>1?atoi(argv[1]):7;
  cpu_set_t s;CPU_ZERO(&s);CPU_SET(cpu,&s);
  if(sched_setaffinity(0,sizeof s,&s)){perror("pin");return 1;}
  double t0=ms();while(ms()-t0<300)sink=chain(100000);
  double c=1e9,l=1e9,t;long k=0;
  for(int r=0;r<7;r++){
    t=ms();sink=chain(10000000);t=ms()-t;if(t<c)c=t;
    t=ms();sink=ilp(2500000);t=ms()-t;if(t<l)l=t;
    k=khz(cpu);
  }
  printf("cpu%d(on %d) %4ldMHz  chain %5.2f cyc/step  ilp %5.2f cyc/step\n",
    cpu,sched_getcpu(),k/1000,c*1e6/1e7*k/1e6,l*1e6/2e7*k/1e6);
  return 0;
}
