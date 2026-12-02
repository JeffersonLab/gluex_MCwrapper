#include <vector>
#include <tuple>
#include <iostream>
#include <TFile.h>
#include <TTree.h>

void CheckBranchCorruption(TString fileName, TString treeName) {
    // Open the ROOT file
    TFile *file = TFile::Open(fileName);
    if (!file || file->IsZombie()) {
        std::cerr << "Error: Cannot open file " << fileName << std::endl;
        return;
    }

    // Get the tree from the file
    TTree *t = (TTree*)file->Get(treeName);
    if (!t) {
        std::cerr << "Error: Cannot find tree " << treeName << " in file " << fileName << std::endl;
        file->Close();
        return;
    }
 
    // Define a vector to store the tuples (branch name, total entry number, corruption percentage, first corrupted entry, last corrupted entry)
    std::vector<std::tuple<TString, Long64_t, double, Long64_t, Long64_t>> corruptionData;

    // Get the list of branches
    TObjArray* branches = t->GetListOfBranches();
    int nBranches = branches->GetEntries();

    std::cout << "Checking " << nBranches << " branches in the tree:" << std::endl;

    // Loop over all branches
    for (int i = 0; i < nBranches; ++i) {
        TBranch* branch = (TBranch*)branches->At(i);
        TString branchName = branch->GetName();
        Long64_t nEntries = branch->GetEntries();

        int corruptedCount = 0;
        Long64_t firstCorrupted = -1;
        Long64_t lastCorrupted = -1;

        // Loop over all entries in the branch to check for corruption
        for (Long64_t j = 0; j < nEntries; ++j) {
            if (branch->GetEntry(j) <= 0) {
                corruptedCount++;
                if (firstCorrupted == -1) {
                    firstCorrupted = j;  // Record the first corrupted entry
                }
                lastCorrupted = j;  // Update the last corrupted entry
            }
        }

        // Calculate the percentage of corrupted entries
        double corruptionPercentage = (double)corruptedCount / (double)nEntries * 100.0;

        // Store the tuple in the vector
        corruptionData.push_back(std::make_tuple(branchName, nEntries, corruptionPercentage, firstCorrupted, lastCorrupted));
    }

    // Print the header for the results
    std::cout << std::left << std::setw(45) << "Branch Name" 
              << std::setw(20) << "Total Entries" 
              << std::setw(20) << "Corrupted(%)" 
              << std::setw(20) << "First Corrupted" 
              << std::setw(15) << "Last Corrupted" 
              << std::endl;

    std::cout << std::string(120, '=') << std::endl;

    // Print the results stored in the vector
    for (const auto& data : corruptionData) {
        if(std::get<2>(data)==0.0) continue;
        std::cout << std::left << std::setw(45) << std::get<0>(data)
                  << std::setw(20) << std::get<1>(data)
                  << std::setw(20) << std::fixed << std::setprecision(2) << std::get<2>(data)
                  << std::setw(20) << std::get<3>(data)
                  << std::setw(15) << std::get<4>(data)
                  << std::endl;
    }

    // Close the ROOT file
    file->Close();
}

void check(){
    //CheckBranchCorruption("tree_antip__B4_mc_gen_051454_000.root", "antip__B4_Tree"); // the good one
    //CheckBranchCorruption("tree_antip__B4_mc_gen_051454_014.root", "antip__B4_Tree");  // the partially corrupted file
    CheckBranchCorruption("merged.root", "antip__B4_Tree"); // merged from the two above
}